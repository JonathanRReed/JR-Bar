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
        .alert("Preview on hardware?", isPresented: WindowPresenter.presentation($store.askingConsent)) {
            Button("Preview") { store.grantConsent(and: store.selected) }
            Button("Cancel", role: .cancel) {
                store.askingConsent = false
                store.pendingHardwarePlay = nil
            }
        } message: {
            Text("The background service will play this on the connected SidePulse hardware for a few seconds, then put the current light back. Attention and critical effects blink; they are clamped to 2 Hz. You will not be asked again.")
        }
        .alert("Save as Effect", isPresented: WindowPresenter.presentation(Binding(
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
            Text("Keeps \(store.savingEffect?.label ?? "this effect") with the parameters you set as a new effect in Yours. Assign it like any other; the original stays as it was.")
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
                        EffectLibraryPane(store: store).frame(minWidth: 360, idealWidth: 440, maxWidth: 480, maxHeight: .infinity)
                        Divider()
                        EffectInspectorPane(store: store).frame(minWidth: 380, maxWidth: .infinity, maxHeight: .infinity)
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
            Button { store.importPack() } label: { Label("Import…", systemImage: "square.and.arrow.down") }
                .help("Import a data-only effect pack (JSON v2); the background service validates it")
                .disabled(!store.isLive)
        }
        ToolbarItem(placement: .automatic) {
            Menu {
                if let effect = store.selected {
                    Button("Export “\(effect.label)”…") { store.exportPack(ids: [effect.id], suggestedName: effect.label) }
                    if let pack = effect.pack, let entry = store.catalog?.pack(pack) {
                        Button("Export pack “\(entry.name)” (\(entry.effectIDs.count))…") { store.exportPack(ids: entry.effectIDs, suggestedName: entry.name) }
                        Divider()
                        Button("Remove pack “\(entry.name)”…") { store.removePack(entry) }
                    }
                    Divider()
                }
                Button("Export every provider animation…") {
                    let ids = store.catalog?.effects.filter { $0.catalog == "provider_animation" }.map(\.id) ?? []
                    store.exportPack(ids: ids, suggestedName: "Provider animations")
                }
            } label: {
                Label("Export…", systemImage: "square.and.arrow.up")
            }
            .help("Write a data-only pack with the current parameters as defaults")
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
            .help("Re-read the registry and assignments (⌘R)")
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
            if store.groups.isEmpty {
                emptyState
            } else if snapshot {
                snapshotList
            } else {
                ScrollViewReader { proxy in
                    List(selection: selection) {
                        ForEach(store.groups, id: \.title) { group in
                            Section {
                                ForEach(group.effects) { effect in
                                    EffectLibraryRow(effect: effect, store: store,
                                                     uses: store.usage(of: effect),
                                                     selected: store.selected?.id == effect.id)
                                        .tag(effect.id)
                                }
                            } header: {
                                Text(group.title)
                            }
                        }
                    }
                    .listStyle(.sidebar)
                    .scrollContentBackground(.hidden)
                    // The light the agent has can sit below the fold. A new
                    // list drops a scroll that comes before its rows.
                    .task(id: store.agent) {
                        try? await Task.sleep(for: .milliseconds(50))
                        if let id = store.selected?.id { proxy.scrollTo(id, anchor: .center) }
                    }
                }
            }
        }
        .background(Color(nsColor: .controlBackgroundColor).opacity(0.5))
    }

    @Environment(\.renderSnapshot) private var snapshot

    private var selection: Binding<String?> {
        Binding(get: { store.selected?.id }, set: { store.selectedID = $0; store.drawSelected() })
    }

    /// The library's rows laid out flat for a render proof's still, which
    /// draws no `List`.
    private var snapshotList: some View {
        SnapshotScrollView {
            VStack(alignment: .leading, spacing: 2) {
                ForEach(store.groups, id: \.title) { group in
                    Text(group.title)
                        .font(JRBarTokens.TypeStyle.caption.font)
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .padding(.horizontal, 10)
                        .padding(.top, 10)
                    ForEach(group.effects) { effect in
                        EffectLibraryRow(effect: effect, store: store, uses: store.usage(of: effect),
                                         selected: store.selected?.id == effect.id)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 3)
                            .background(RoundedRectangle(cornerRadius: JRBarTokens.Radius.control, style: .continuous)
                                .fill(store.selected?.id == effect.id ? AnyShapeStyle(.tint.opacity(0.18)) : AnyShapeStyle(Color.clear)))
                    }
                }
            }
            .padding(.horizontal, 8)
        }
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

struct EffectLibraryRow: View {
    let effect: EffectDefinition
    @Bindable var store: EffectStudioStore
    let uses: [EffectAssignment]
    let selected: Bool

    /// The effect in the agent's colour, once the daemon has drawn it.
    @ViewState private var program: String?
    @ViewState private var hovering = false

    private var current: Bool { effect.isAgentLight && store.motion(of: store.lightAgent) == effect.id }

    var body: some View {
        let agent = store.name(ofAgent: store.lightAgent)
        HStack(spacing: JRBarTokens.Space.md) {
            LEDStripPreview(program: program ?? "off", ledCount: 8, style: .band, dotSize: 9, showsBackground: false)
                .frame(width: 116)
                .padding(JRBarTokens.Space.sm)
                .background(LEDStage(cornerRadius: JRBarTokens.Radius.tile))
            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 5) {
                    Text(effect.label).fontWeight(.medium).lineLimit(1)
                    if let pack = effect.pack { Badge(text: pack, color: .purple) }
                }
                Text(effect.isAgentLight ? effect.summary : "Plays on an event. \(effect.summary)")
                    .foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption).lineLimit(2)
                    .help(effect.description)
            }
            Spacer(minLength: 0)
            if current {
                Label(agent, systemImage: "checkmark")
                    .foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption).lineLimit(1)
                    .help("\(agent) has \(effect.label)")
            } else if effect.isAgentLight, hovering || selected {
                Button("Use") { store.use(effect) }
                    .controlSize(.small)
                    .disabled(!store.canUse(effect))
                    .help("Use \(effect.label) for \(agent) instead of \(store.label(ofEffect: store.motion(of: store.lightAgent)))")
                    .accessibilityHidden(true)
            }
        }
        .task(id: store.rowKey(for: effect)) {
            if let drawn = await store.rowProgram(for: effect) { program = drawn }
        }
        .onHover { hovering = $0 }
        .padding(.vertical, 2)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(effect.label)\(effect.pack.map { ", pack \($0)" } ?? ""), \(effect.summary)\(current ? " \(agent) has it." : "")")
        .accessibilityAction(named: "Use for \(agent)") { store.use(effect) }
        .contextMenu {
            if effect.isAgentLight {
                Button("Use for \(agent)") { store.use(effect) }.disabled(!store.canUse(effect))
            }
            Button("Assign…") { store.beginAssigning(effect) }
            // The consent alert replays `store.selected`; select first so
            // it previews this row's effect, not whatever is selected.
            Button("Preview on hardware") {
                store.selectedID = effect.id
                store.previewOnHardware(effect)
            }
            .disabled(!store.hasHardware)
            Divider()
            if EffectStudioYours.canSave(effect), !effect.parameters.isEmpty {
                Button("Save as Effect…") {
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
                    Button("Remove from \(store.targetTitle(for: assignment)) (\(assignment.scope.label.lowercased()))") {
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
                    header(effect)
                    preview(effect)
                    actions(effect)
                    if effect.safety.warns || effect.id == "blink" || effect.parameter(named: "cadence") != nil {
                        safety(effect)
                    }
                    if !effect.parameters.isEmpty { parameters(effect) }
                    usedBy(effect)
                }
                .padding(WindowMetrics.margin)
            }
            .id(effect.id)
        } else {
            WindowEmptyState(symbol: "sparkles.rectangle.stack", title: "Pick an effect",
                             text: "Choose an effect from the list to see it, change it and give it to an agent.")
        }
    }

    private func header(_ effect: EffectDefinition) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(effect.label).jrbarType(.heading).fontWeight(.semibold)
                if let pack = effect.pack {
                    Badge(text: "pack · \(pack)", color: .purple)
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

    /// Give it to the agent in front, try it on the light, or put it
    /// somewhere else.
    private func actions(_ effect: EffectDefinition) -> some View {
        let agent = store.name(ofAgent: store.lightAgent)
        let now = store.motion(of: store.lightAgent)
        return VStack(alignment: .leading, spacing: 6) {
            WrapRow(spacing: JRBarTokens.Space.sm) {
                if effect.isAgentLight {
                    Button(now == effect.id ? "Save for \(agent)" : "Use for \(agent)") { store.use(effect) }
                        .buttonStyle(.borderedProminent)
                        .disabled(!store.canUse(effect))
                }
                Button {
                    store.previewOnHardware(effect)
                } label: {
                    if store.hardwarePreviewActive {
                        Label("On \(store.playSurface.name) · \(store.hardwarePreviewRemaining) s", systemImage: "light.beacon.max.fill")
                    } else {
                        Label("Preview on \(store.playSurface.name)", systemImage: store.hasHardware ? "light.beacon.max" : "rectangle.topthird.inset.filled")
                    }
                }
                .disabled(store.hardwarePreviewActive || store.hardwarePreviewInFlight || !store.isLive)
                .help(store.previewSurface.map { "Play this effect on \($0.name) (\($0.ledCount) LEDs) for 5 seconds, then revert" }
                      ?? "No strip or Dot is connected. Play it on the Screen Bar for 5 seconds, then revert")
                Button("Assign…") { store.beginAssigning(effect) }
                    .keyboardShortcut(.return, modifiers: .command)
                    .help("Use this effect for a state, scene, project or device (⌘↩)")
                if store.rendering { DelayedWait(size: 12) }
            }
            Text(actionNote(effect, agent: agent, now: now))
                .foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func actionNote(_ effect: EffectDefinition, agent: String, now: String) -> String {
        guard effect.isAgentLight else {
            return "This one plays once, on an event such as a finish. Assign it to a state, scene or device."
        }
        if now != effect.id { return "Replaces \(store.label(ofEffect: now))." }
        return store.canUse(effect) ? "\(agent) has this light. Save to keep your changes." : "\(agent) has this light."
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

    @ViewBuilder
    private func parameters(_ effect: EffectDefinition) -> some View {
        HStack {
            WindowSectionTitle("Adjust", symbol: "slider.horizontal.3")
            if store.hasEdits(effect) {
                Button("Reset to defaults") { store.resetParameters(effect) }.controlSize(.small)
            }
            if EffectStudioYours.canSave(effect), !effect.parameters.isEmpty {
                Button("Save as Effect…") { store.beginSaving(effect) }
                    .controlSize(.small)
                    .disabled(store.yoursBusy)
                    .help("Keep these parameters as a new effect of your own, in Yours")
            }
        }
        let values = store.values(for: effect)
        VStack(spacing: 0) {
            ForEach(effect.parameters) { parameter in
                EffectParameterRow(parameter: parameter, value: values[parameter.name] ?? parameter.defaultValue, effectID: effect.id) { value in
                    store.setValue(value, for: parameter, of: effect)
                }
                if parameter.id != effect.parameters.last?.id { Divider().padding(.leading, 12) }
            }
        }
        .windowWell(padding: 0)
    }

    @ViewBuilder
    private func usedBy(_ effect: EffectDefinition) -> some View {
        let uses = store.usage(of: effect)
        if !uses.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                WindowSectionTitle("Used by", symbol: "arrow.triangle.branch")
                ForEach(uses) { assignment in
                    HStack(spacing: 6) {
                        Image(systemName: "arrow.turn.down.right").foregroundStyle(JRBarTokens.Ink.decorative)
                        Text("\(assignment.scope.label) · \(store.targetTitle(for: assignment))")
                        if !assignment.parameters.isEmpty, assignment.parameters != effect.defaultParameters {
                            Text("· tuned").font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.tertiary)
                        }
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
            if store.assignments != nil {
                EffectSituationPanel(store: store)
            }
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
                    Text("No assignments").jrbarType(.headline)
                    Button("Choose an effect") { store.mode = .effects }.buttonStyle(.link)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(JRBarTokens.Space.md)
                .background(JRBarTokens.Ink.group, in: RoundedRectangle(cornerRadius: JRBarTokens.Radius.group))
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
            VStack(alignment: .leading, spacing: 8) {
                Text(connected ? "Current output" : "Last output · \(service.lowercased())")
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .jrbarType(.caption).fontWeight(.semibold)
                ForEach(lights.surfaces.keys.sorted(), id: \.self) { name in
                    if let surface = lights.surfaces[name] {
                        HStack(spacing: 8) {
                            Text(Self.label(name)).jrbarType(.caption)
                            Spacer(minLength: 4)
                            LEDStripPreview(program: surface.program, ledCount: surface.ledCount ?? 8,
                                            style: .dots, dotSize: 5, spacing: 3, paused: !connected, showsBackground: true)
                                .frame(width: 116, height: 20)
                        }
                    }
                }
            }
            .padding(.bottom, 10)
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
                            style: .band, dotSize: 6, paused: !selected, showsBackground: false)
                .frame(width: 40)
            VStack(alignment: .leading, spacing: 1) {
                Text(title).lineLimit(1)
                HStack(spacing: 4) {
                    Text(suppressed ? "Hidden in this scope" : (effect?.label ?? "Effect unavailable: \(assignment.effectID)"))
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
            .help(suppressed ? "Stop suppressing this scope" : "Remove this assignment")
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
            Button(suppressed ? "Stop suppressing this scope" : "Remove assignment", role: .destructive, action: remove)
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
                    Text("Assign “\(effect?.label ?? "")”").jrbarType(.title3).fontWeight(.semibold)
                }
            }
            Form {
                Picker("Scope", selection: Binding(get: { store.draftIsMix ? "mix" : store.draftScope.rawValue }, set: { value in
                    store.draftIsMix = value == "mix"
                    if let scope = EffectScope(rawValue: value) {
                        store.draftScope = scope
                        store.draftTarget = store.defaultTarget(for: scope)
                    }
                })) {
                    ForEach(EffectScope.allCases) { Text($0.label).tag($0.rawValue) }
                    if store.mixSupported { Text("When several providers work").tag("mix") }
                }
                if !store.draftIsMix { target }
                if let effect, !effect.parameters.isEmpty {
                    Toggle("Keep the parameters shown for this target", isOn: $store.draftUsesParameters)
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
                Label("\(effect.safety.label) effect: it will blink on that scope. The background service clamps it to 2 Hz.", systemImage: "exclamationmark.triangle.fill")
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
                Label("Replaces \(name) on \(draft?.scope.label.lowercased() ?? "") \(store.targetTitle(for: existing))",
                      systemImage: "arrow.triangle.swap")
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .jrbarType(.caption)
            }
            HStack {
                if let draft, store.isRemoving(draft) {
                    Text("Removing this scope's assignment…")
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.caption)
                }
                if store.assignmentSaving, !store.assignmentSavingThisDraft {
                    Text("Finishing previous assignment…")
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.caption)
                }
                Spacer()
                Button(store.assignmentSavingThisDraft ? "Close" : "Cancel") { store.assigning = false }
                    .keyboardShortcut(.cancelAction)
                Button(store.assignmentSavingThisDraft ? "Assigning…" : "Assign") { _ = store.commitAssignment() }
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
            Picker("State", selection: $store.draftTarget) {
                ForEach(EffectSemantic.assignable) { Text($0.label).tag($0.rawValue) }
            }
            Text("Ask and Error keep their reserved alerts. Change their colours in \(SettingsPageNames.path(SettingsPageNames.lights)).")
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.caption)
                .fixedSize(horizontal: false, vertical: true)
            Text("Working, idle and the rest are looks, not events. Set them per provider or under Lighting.")
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.caption)
                .fixedSize(horizontal: false, vertical: true)
        case .scene:
            Picker("Scene", selection: $store.draftTarget) {
                ForEach(EffectScene.allCases) { Text($0.label).tag($0.rawValue) }
            }
        case .provider:
            Picker("Provider", selection: $store.draftTarget) {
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
                TextField("Instance id", text: $store.draftTarget, prompt: Text("provider:instance, e.g. claude:work"))
            } else {
                Picker("Instance", selection: $store.draftTarget) {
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
        case .globalWithTarget: return "Everywhere takes no target."
        case .missingTarget: return "This scope needs a target."
        case .urgentSemantic: return "Ask and Error keep their reserved effects."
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
