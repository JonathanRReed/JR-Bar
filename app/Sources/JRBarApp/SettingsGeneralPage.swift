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
                HStack {
                    Button("Check Now") { store.checkForUpdates() }
                        .disabled(!store.updaterAvailable)
                        .help(store.updaterHint ?? "Look for a newer JR-Bar")
                    Menu {
                        Picker("Update channel", selection: $store.updateChannel) {
                            Text("Stable").tag("stable")
                            Text("Beta").tag("beta")
                        }
                    } label: { Image(systemName: "ellipsis") }
                    .menuStyle(.borderlessButton)
                    .fixedSize()
                    .accessibilityLabel("Update channel")
                    .id(SettingsStore.rowAnchor("Update channel"))
                }
            }
            .id(SettingsStore.rowAnchor("Check Now"))
            Toggle("Check automatically", isOn: Binding(
                get: { store.automaticUpdateChecks }, set: { store.setAutomaticUpdateChecks($0) }
            ))
            .disabled(!store.updaterAvailable)
            .settingRowStyle()
            .id(SettingsStore.rowAnchor("Check automatically"))
            SettingsNavigationRow("What’s New…") {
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

/// `menu_bar_icon_style` as five rows, each drawing the style it names on
/// a strip of menu bar, from the live providers when the daemon has any
/// (so the preview is the reader's own menu bar) and from a sample
/// otherwise.
struct MenuBarStylePicker: View {
    @Bindable var store: SettingsStore

    private var current: StatusIconStyle { StatusIconStyle(setting: store.menuBarIconStyle) }

    /// The configured provider colours, read as one path.
    private var colors: SettingsDocument { store.values.document(["colors.agent_colors"]) }

    /// The tracked providers selected for the menu bar, in its saved order.
    private var shownProviders: [CoreProviderUsage] {
        let preferred = store.values.strings("usage_graph_providers") ?? []
        let providers = AppDelegate.meteredProviders(preferred: preferred, usage: store.isLive ? store.core.usage : [])
        return store.providerList.arranged(providers, provider: { $0.id }, surface: .menuBar)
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
        let tileColors = colors
        let shown = shownProviders
        let meters = makeMeters(shown, colors: tileColors)
        let overflow = max(0, shown.count - StatusIconRenderer.maxMeters)
        let sessions = makeSessions(colors: tileColors)
        SettingsRow("Menu bar icon") {
            MenuBarPreview(style: current, meters: meters, overflow: overflow, sessions: sessions, label: labelText)
            Picker("Menu bar icon", selection: $store.menuBarIconStyle) {
                ForEach(StatusIconStyle.allCases, id: \.self) { style in Text(style.title).tag(style.rawValue) }
            }
            .labelsHidden()
            .frame(width: 128)
        }
        .settingControl("menu_bar_icon_style")
    }

    private var labelText: String? {
        guard store.isLive, let aggregate = store.core.state?.aggregate else {
            return StatusIconRenderer.label(active: 2, needsYou: 1, ready: 0)
        }
        return StatusIconRenderer.label(active: aggregate.active, needsYou: aggregate.needsYou, ready: aggregate.ready)
            ?? "quiet"
    }
}

/// The status item as it would look, drawn by the same renderer the menu
/// bar uses, on a strip that reads as a menu bar in either appearance.
struct MenuBarPreview: View {
    let style: StatusIconStyle
    let meters: [StatusMeter]
    let overflow: Int
    let sessions: [SessionDot]
    let label: String?
    /// The strip's width; nil fills the space it is given (the gallery).
    var width: CGFloat? = MenuBarPreview.width
    @Environment(\.colorScheme) private var scheme

    /// Wide enough for the roomiest preview (the label style's "1 ask · 2
    /// working", which is as long as `StatusIconRenderer.label` gets), so
    /// every row's text starts at the same x and none of them truncates.
    static let width: CGFloat = 152

    /// The ring reads the leading meter the way the bar's own does: a
    /// stale or unread lead draws no ring rather than a made-up figure.
    private var ringFraction: Double? {
        guard let lead = meters.first else { return 0.42 }
        return lead.stale ? nil : lead.fraction
    }

    private var spec: StatusIconSpec {
        StatusIconSpec(style: style,
                       ringFraction: ringFraction,
                       tintHex: "#00E5FF",
                       meters: style.isMeters || style == .compactPercent ? meters : [],
                       overflow: style.isMeters ? overflow : 0,
                       dot: style.isMeters ? .working : .idle,
                       sessions: style == .agents || style == .orbit ? sessions : [],
                       phase: 0.5)
    }

    var body: some View {
        let image = StatusIconRenderer.shared.image(for: spec)
        let size = StatusIconRenderer.size(for: spec)
        HStack(spacing: 5) {
            if style == .hidden {
                // Nothing stands in the bar; a struck eye says so instead
                // of an empty strip that reads as a preview still loading.
                Image(systemName: "eye.slash")
                    .font(JRBarTokens.TypeStyle.callout.font.weight(.medium))
                    .foregroundStyle(.tertiary)
            } else {
                Image(nsImage: image)
                    .renderingMode(image.isTemplate ? .template : .original)
                    .foregroundStyle(image.isTemplate && !style.isMeters && style != .agents ? Color(nsColor: NSColor(hex: "#00E5FF") ?? .labelColor) : .primary)
                    .frame(width: size.width, height: size.height)
            }
            if style == .glyphLabel, let label {
                Text(label).font(JRBarTokens.TypeStyle.caption.font.weight(.medium)).monospacedDigit()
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
                store, "Keep the Mac awake", path: "agent_keep_awake_enabled",
                default: true)
            SettingPicker(
                store, "With the lid closed", subtitle: closedLidNote, path: "closed_lid_awake_policy",
                options: [
                    ("never", "Never"), ("agents", "While agents work"), ("always", "Always"),
                ], default: "never", segmented: true)

        }
    }

    private var closedLidNote: String {
        ClosedLidNote.text(store.closedLid)
    }
}
