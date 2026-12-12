import AppKit
import JRBarUI
import JRBarCore
import JRBarLEDS
import SwiftUI

struct GeneralPage: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingsGroup {
            LoginItemRow(store: store)
            MenuBarStylePicker(store: store)
            SummonShortcutRow(store: store, target: .panel)
        }
        .onAppear { store.refreshLaunchAtLogin() }

        PowerGroup(store: store)
        updates
    }

    private var updates: some View {
        SettingGroup("Updates") {
            SettingRow(softwareUpdateSubtitle, subtitle: store.updaterAvailable ? nil : store.updaterHint) {
                Button(SettingsFormRows.checkNow.title) { store.checkForUpdates() }
                    .disabled(!store.updaterAvailable)
                    .help(store.updaterHint ?? "Look for a newer JR-Bar")
            }
            .id(SettingsStore.rowAnchor("Check Now"))
            // The channel in plain sight, with the one in force selected.
            SettingRow(SettingsFormRows.updateChannel.title, subtitle: "Stable gets finished releases. Beta gets early builds first. Kept on this Mac.") {
                Picker(SettingsFormRows.updateChannel.title, selection: $store.updateChannel) {
                    Text("Stable").tag("stable")
                    Text("Beta").tag("beta")
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .frame(width: 140)
                .accessibilityLabel(SettingsFormRows.updateChannel.title)
                .accessibilityValue(store.updateChannel == "beta" ? "Beta" : "Stable")
            }
            .id(SettingsStore.rowAnchor("Update channel"))
            Toggle(SettingsFormRows.checkAutomatically.title, isOn: Binding(
                get: { store.automaticUpdateChecks }, set: { store.setAutomaticUpdateChecks($0) }
            ))
            .disabled(!store.updaterAvailable)
            .settingRowStyle()
            .id(SettingsStore.rowAnchor("Check automatically"))
            SettingsNavigationRow(SettingsFormRows.whatsNew.title) {
                _ = Task { await AppCommandRouter.shared.perform(.window(.whatsNew)) }
            }
        }
        .onAppear { store.refreshUpdater() }
    }

    private var softwareUpdateSubtitle: String {
        let version = AppVersion.describe()
        guard store.updaterAvailable else { return "JR-Bar \(version)" }
        guard let checked = store.lastUpdateCheck else { return "JR-Bar \(version) · never checked" }
        return "JR-Bar \(version) · last checked \(checked.formatted(.relative(presentation: .named)))"
    }
}

/// Choose a status icon and preview it with live data or a sample.
struct MenuBarStylePicker: View {
    @Bindable var store: SettingsStore

    private var current: StatusIconStyle { StatusIconStyle(setting: store.menuBarIconStyle) }

    /// The configured provider colours, read as one path.
    private var colors: SettingsDocument { store.values.document(["colors.agent_colors"]) }

    /// The tracked providers selected for the menu bar, in its saved order.
    private var shownProviders: [CoreProviderUsage] {
        let preferred = store.values.strings("usage_graph_providers") ?? []
        let providers = AppDelegate.meteredProviders(preferred: preferred, usage: store.isLive ? store.core.usage : [])
        let visible = store.providerList.arranged(providers, provider: { $0.id }, surface: .menuBar)
        return MeterOrder.arranged(visible, order: store.meterOrder)
    }

    /// The meters as the menu bar would draw them now; a sample while the
    /// core is away.
    private func makeMeters(_ shown: [CoreProviderUsage], colors: SettingsDocument) -> [StatusMeter] {
        guard store.isLive else { return StatusItemController.sampleMeters }
        let now = Date().timeIntervalSince1970
        return shown.prefix(StatusIconRenderer.maxMeters).map { provider in
            StatusItemController.previewMeter(for: provider, document: colors, now: now)
        }
    }

    /// The session dots as the menu bar would draw them now: the live
    /// sessions in the panel's order, or a sample while the core is away.
    private func makeSessions(colors: SettingsDocument) -> [SessionDot] {
        let live = store.isLive ? store.core.sessions : []
        guard store.isLive else { return StatusItemController.sampleSessionDots }
        let ordered = store.providerList.arranged(live.sorted { Self.rank($0) < Self.rank($1) },
                                                  provider: { $0.provider }, surface: .menuBar)
        return ordered.map { session in
            let activity = SessionActivity.reduce(session)
            let state: StatusDotState = session.ask != nil || activity == .waiting ? .ask
                : activity == .failed ? .error
                : activity == .working ? .working
                : activity == .done ? .done : .idle
            let accent = activity == .working ? ProviderStyle.style(for: session.provider, document: colors).accentHex : nil
            return SessionDot(id: session.id, state: state, accentHex: accent)
        }
    }

    /// Asks lead, then failures, work and done — the panel's order.
    private static func rank(_ session: CoreSession) -> Int {
        if session.ask != nil { return 0 }
        switch SessionActivity.reduce(session) {
        case .waiting: return 1
        case .failed: return 2
        case .working: return 3
        case .done: return 4
        case .ended: return 5
        case .idle: return 6
        }
    }

    var body: some View {
        let style = current
        let shown = style.isMeters ? shownProviders : []
        let meters = style.isMeters ? makeMeters(shown, colors: colors) : []
        let overflow = max(0, shown.count - StatusIconRenderer.maxMeters)
        let sessions = style == .agents ? makeSessions(colors: colors) : []
        SettingsRow(SettingsFormRows.menuBarIcon.title) {
            MenuBarPreview(style: style, meters: meters, overflow: overflow, sessions: sessions, mark: markState)
            Picker(SettingsFormRows.menuBarIcon.title, selection: $store.menuBarIconStyle) {
                ForEach(StatusIconStyle.allCases, id: \.self) { style in Text(style.title).tag(style.rawValue) }
            }
            .labelsHidden()
            .frame(width: 128)
        }
        .settingControl("menu_bar_icon_style")
        if style.isMeters && (shown.count > 1 || !store.meterOrder.isEmpty) {
            MeterOrderRow(store: store, providers: shown.map(\.id))
        }
    }

    private var markState: StatusMarkState {
        guard current == .mark || current == .markNumbers else { return StatusMarkState() }
        guard store.isLive, let aggregate = store.core.aggregate else {
            return StatusMarkState()
        }
        let now = Date()
        let threshold = store.values.array("quota_alert_thresholds")?.compactMap(\.doubleValue).min() ?? 90
        let failed = store.core.sessions.filter { $0.signalsFailure(at: now.timeIntervalSince1970) }.count
        let quota = StatusMenuLines.tightestQuota(store.core.usage, core: store.core, threshold: threshold, now: now)
        return StatusMarkState(working: aggregate.active, asks: aggregate.needsYou, failed: failed, quota: quota)
    }
}

/// Apply the icon override only after visibility and account selection.
enum MeterOrder {
    static func arranged(_ providers: [CoreProviderUsage], order: [String]) -> [CoreProviderUsage] {
        guard !order.isEmpty else { return providers }
        return MenuBarProviderPreferences(order: order).arranged(providers, provider: { $0.id })
    }

    static func swapping(_ source: String, with target: String, shown: [String], saved: [String]) -> [String] {
        guard source != target, shown.contains(source), shown.contains(target) else { return saved }
        // Keep the positions of providers that are temporarily signed out.
        var seen = Set<String>()
        var order = (saved + shown).filter { seen.insert($0).inserted }
        guard let a = order.firstIndex(of: source), let b = order.firstIndex(of: target) else { return saved }
        order.swapAt(a, b)
        return order
    }
}

struct MeterOrderRow: View {
    let store: SettingsStore
    let providers: [String]
    @ViewState private var choosing: String?

    var body: some View {
        SettingsRow("Meter order") {
            ForEach(Array(providers.prefix(StatusIconRenderer.maxMeters).enumerated()), id: \.element) { index, id in
                slot(index: index, id: id)
            }
            Button("Reset") { store.setMeterOrder([]) }
                .disabled(store.meterOrder.isEmpty)
                .help("Use the order in Agents")
        }
    }

    private func swap(_ source: String, _ target: String) {
        store.setMeterOrder(MeterOrder.swapping(source, with: target, shown: providers, saved: store.meterOrder))
    }

    private func slot(index: Int, id: String) -> some View {
        let name = ProviderPalette.displayName(for: id)
        let presented = Binding(get: { choosing == id }, set: { if !$0 && choosing == id { choosing = nil } })
        return Button { choosing = id } label: {
            HStack(spacing: JRBarTokens.Space.xs) {
                ProviderLogoTile(provider: id, size: 22, accent: store.providerStyle(id).accent)
                Image(systemName: "chevron.down").foregroundStyle(.secondary).jrbarType(.caption)
            }.contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .popover(isPresented: WindowPresenter.presentation(presented)) {
            ScrollView {
                VStack(spacing: JRBarTokens.Space.xs) {
                    ForEach(providers, id: \.self) { choice in
                        Button {
                            choosing = nil
                            swap(id, choice)
                        } label: {
                            HStack {
                                ProviderLogoTile(provider: choice, accent: store.providerStyle(choice).accent)
                                Text(ProviderPalette.displayName(for: choice))
                                Spacer()
                                if choice == id { Image(systemName: "checkmark") }
                            }.frame(height: 26).contentShape(Rectangle())
                        }
                        .buttonStyle(.borderless)
                        .accessibilityAddTraits(choice == id ? .isSelected : [])
                    }
                }.padding(JRBarTokens.Space.sm)
            }
            .frame(width: 204, height: min(316, 16 + CGFloat(providers.count) * 30))
        }
        .help("Meter \(index + 1), \(name). Choose a provider or drag to swap.")
        .accessibilityLabel("Meter \(index + 1) from the left, \(name)")
        .draggable(id)
        .dropDestination(for: String.self) { values, _ in
            guard let source = values.first, source != id, providers.contains(source) else { return false }
            swap(source, id)
            return true
        }
    }
}

/// The status item as it would look, drawn by the same renderer the menu
/// bar uses, on a strip that reads as a menu bar in either appearance.
struct MenuBarPreview: View {
    let style: StatusIconStyle
    let meters: [StatusMeter]
    let overflow: Int
    let sessions: [SessionDot]
    let mark: StatusMarkState
    /// The strip's width; nil fills the space it is given (the gallery).
    var width: CGFloat? = MenuBarPreview.width
    @Environment(\.colorScheme) private var scheme

    static let width: CGFloat = 152

    var body: some View {
        let face = mark.face(for: style)
        let spec = StatusItemController.faceSpec(
            style: style, tint: NSColor(hex: "#00E5FF"), markCap: face.cap,
            meters: meters, overflow: overflow, dot: .working, sessions: sessions, phase: 0.5)
        let image = StatusIconRenderer.shared.image(for: spec)
        let size = StatusIconRenderer.size(for: spec)
        HStack(spacing: 5) {
            Image(nsImage: image)
                .renderingMode(image.isTemplate ? .template : .original)
                .foregroundStyle(.primary)
                .frame(width: size.width, height: size.height)
            if (style == .mark || style == .markNumbers), let label = face.label {
                Text(label).font(JRBarTokens.TypeStyle.caption.font.weight(.medium)).monospacedDigit()
                    .lineLimit(1)
                    .minimumScaleFactor(0.7)
            }
        }
        .padding(.horizontal, 7)
        // One width for every chip, so the names beside them line up.
        .frame(width: width, height: 26)
        .frame(maxWidth: width == nil ? .infinity : nil)
        .background(RoundedRectangle(cornerRadius: JRBarTokens.Radius.tile, style: .continuous).fill(Color.primary.opacity(0.07)))
    }
}

/// Automatic agent holds and the safeguards shared by every hold.
struct PowerGroup: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingGroup("While agents work") {
            SettingToggle(
                store, SettingsFormRows.keepTheMacAwake.title, path: SettingsFormRows.keepTheMacAwake.path,
                default: true)
            SettingPicker(
                store, SettingsFormRows.withTheLidClosed.title, subtitle: closedLidNote, path: SettingsFormRows.withTheLidClosed.path,
                options: [
                    ("never", "Never"), ("agents", "While agents work"), ("always", "Always"),
                ], default: "never", segmented: true)

        }
    }

    private var closedLidNote: String {
        ClosedLidNote.text(store.closedLid)
    }
}
