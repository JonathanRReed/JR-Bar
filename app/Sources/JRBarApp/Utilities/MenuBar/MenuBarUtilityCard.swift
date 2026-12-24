import AppKit
import JRBarCore
import JRBarUI
import SwiftUI

/// The Menu Bar utility's card on the Utilities page — `ToyCard`'s
/// shell (docs/UTILITIES.md: one visual language, two registries) over
/// a `MenuBarUtility` toy.
struct MenuBarUtilityCard: View {
    let utility: MenuBarUtility
    let tint: Color

    var body: some View {
        ToyCard(toy: utility, tint: tint)
    }
}

/// The Dock utility's card — same shell, a `Toy` conformance on
/// `DockUtility` provides the rows (see `DockUtilityCard`'s controls).
struct DockUtilityCard: View {
    let utility: DockUtility
    let tint: Color

    var body: some View {
        ToyCard(toy: utility, tint: tint)
    }
}

/// Hiding status, everyday controls and one disclosure for the remaining options.
struct MenuBarUtilityControls: View {
    let utility: MenuBarUtility
    @Environment(\.renderSnapshot) private var renderSnapshot
    let showAdvanced: Bool

    /// The card body, Advanced folded; a render proof opens it.
    init(utility: MenuBarUtility, showAdvanced: Bool = false) {
        self.utility = utility
        self.showAdvanced = showAdvanced
    }

    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
            SettingGroup("Your bar") {
                hidingBanner
                if !utility.switchesStand { yourBar }
                switchOption
            }
            SettingGroup("Hidden items") {
                revealBasics
                itemSpacing
                providerPicker
            }
            SettingsFeatureMoreOptions(id: utility.id, initiallyExpanded: showAdvanced) {
                SettingsFeatureOptionSection(card: utility.id, title: "Showing items", summary: showingSummary, initiallyExpanded: showAdvanced) {
                    SettingGroup("How items appear") { revealOptions }
                    SettingGroup("Items blocked by the notch or menus") { displayRules }
                    SettingGroup("Show or hide items now") { managerControls }
                }
                SettingsFeatureOptionSection(card: utility.id, title: "Appearance", summary: appearanceSummary, initiallyExpanded: showAdvanced) {
                    SettingGroup("Hidden item appearance") { covers }
                    SettingGroup("Spacing") { customSpacing }
                }
                SettingsFeatureOptionSection(card: utility.id, title: "Shortcuts and rules", summary: automationSummary, initiallyExpanded: showAdvanced) {
                    MenuBarAutomationControls(utility: utility)
                }
                SettingsFeatureOptionSection(card: utility.id, title: "Profiles", summary: profileSummary, initiallyExpanded: showAdvanced) {
                    MenuBarProfilesControls(utility: utility)
                    deskProfileEditor
                    displayProfileEditor
                }
                SettingsFeatureOptionSection(card: utility.id, title: "Troubleshooting", summary: utility.accessibilityGranted ? "See what JR-Bar can read" : "Accessibility access is off", initiallyExpanded: showAdvanced) {
                    diagnostics
                }
            }
        }
        .onAppear {
            if !renderSnapshot { utility.refreshListing() }
        }
    }

    private var showingSummary: String {
        let settings = utility.settings()
        let method = settings.revealStyle == .bar ? SurfaceWords.hiddenItemsList : "On the menu bar"
        let count = [settings.revealOnHover, settings.revealOnClick, settings.revealOnScroll].filter { $0 }.count
        return "\(method) · \(count) ways to show items"
    }

    private var appearanceSummary: String {
        let s = utility.settings()
        let baseline = MenuBarSettings()
        let changed = s.itemSpacing != baseline.itemSpacing || s.barUnderlay != baseline.barUnderlay
            || s.coverMaterial != baseline.coverMaterial || s.coverTint != baseline.coverTint
            || s.coverRoundness != baseline.coverRoundness || s.showCoverSeparator != baseline.showCoverSeparator
            || !s.sections.isEmpty
        return changed ? "Custom spacing or appearance" : "Default spacing and appearance"
    }

    private var automationSummary: String {
        let keys = utility.resolvedHotkeyBindings().filter(\.enabled).count
        let settings = utility.settings()
        let rules = settings.triggerRules.filter(\.enabled).count + settings.curation.stateRules.filter(\.enabled).count
        let shortcutCount = keys == 1 ? "1 shortcut set" : "\(keys) shortcuts set"
        let ruleCount = rules == 0 ? "no rules on" : rules == 1 ? "1 rule on" : "\(rules) rules on"
        return shortcutCount + " · " + ruleCount
    }

    private var profileSummary: String {
        let count = utility.settings().profiles.count
        if count == 0 { return "No saved layouts" }
        return count == 1 ? "1 saved layout" : "\(count) saved layouts"
    }

    private var hidingBanner: some View {
        let inputs = utility.hidingStatusInputs
        let status = MenuBarHidingStatus.assess(inputs)
        return MenuBarHidingBanner(status: status, summary: MenuBarCardCopy.status(inputs)) { utility.perform($0) }
            .help(inputs.noRoom ? status.detail : "")
    }

    /// Hiding with macOS's own switches: the option, and its list of apps.
    private var switchOption: some View {
        let switches = utility.switches
        let items = utility.listedItems
        return MenuBarSwitchSection(
            content: utility.switchContent,
            isOn: Binding(get: { utility.settings().curation.switches.enabled }, set: { switches?.setEnabled($0) }),
            icon: { app in
                let entry = switches?.outcome?.list?.entries[app]
                let listed = items.first { $0.bundleID == app }
                    ?? items.first { item in item.bundleID.map { entry?.covers($0) == true } ?? false }
                return listed.flatMap { MenuBarAppIcons.icon(for: $0) }
            },
            onPick: { switches?.setHidden($1, app: $0) },
            onAction: { utility.perform($0) })
            .disabled(switches == nil)
    }

    private var yourBar: some View {
        let content = utility.positionContent
        return VStack(alignment: .leading, spacing: JRBarTokens.Space.xs) {
            MenuBarPositionDiagram(content: content) { entry, section in
                utility.setSection(section, for: entry.item.id)
            }
            Text(SettingsWords.menuBarDragHelp)
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.caption)
            if content.parked > 0 {
                CardNote(MenuBarPositionCopy.remainder(count: content.parked), symbol: "tray.full")
            }
        }
    }

    @ViewBuilder private var revealBasics: some View {
        Toggle(isOn: utility.bind(\.revealOnHover)) {
            SettingLabel(title: "Show on hover",
                subtitle: "Hover over the empty part to the left of the JR-Bar icon.")
        }
        Toggle(isOn: utility.bind(\.revealOnClick)) {
            SettingLabel(title: "Show on click",
                subtitle: "Click the empty part to the left of the JR-Bar icon.")
        }
        MenuBarRehidePicker(utility: utility)
    }

    private var itemSpacing: some View {
        LabeledContent {
            Picker(selection: utility.bind(\.itemSpacing)) {
                Text("System").tag(0)
                Text("Roomy").tag(14)
                Text("Compact").tag(8)
                Text("Tight").tag(4)
            } label: {
                EmptyView()
            }
            .labelsHidden().pickerStyle(.segmented)
            .fixedSize()
        } label: {
            SettingLabel(title: "Item spacing",
                subtitle: "Applies to all menu bar items as their apps reopen.")
        }
    }

    @ViewBuilder private var providerPicker: some View {
        Picker(selection: utility.providerBinding) {
            Text("JR-Bar").tag(MenuBarProvider.jrbar)
            ExternalProviderOption(name: "Bartender", value: MenuBarProvider.bartender, installed: ExternalProviders.bartender.installed)
            ExternalProviderOption(name: "Ice", value: MenuBarProvider.ice, installed: ExternalProviders.ice.installed)
            ExternalProviderOption(name: "Hidden Bar", value: MenuBarProvider.hiddenBar, installed: ExternalProviders.hiddenBar.installed)
        } label: {
            SettingLabel(title: "Menu bar manager",
                         subtitle: "Choosing another app opens it and pauses JR-Bar’s hiding.")
        }
        .pickerStyle(.menu)
        .padding(.vertical, SettingsMetrics.rowPadding)
        if let note = utility.providerNote {
            HStack(spacing: SettingsMetrics.s) {
                CardNote(note, symbol: "arrow.triangle.2.circlepath")
                if utility.externalURL != nil {
                    Spacer(minLength: SettingsMetrics.s)
                    Button("Open") { utility.openExternal() }
                        .controlSize(.small)
                }
            }
        }
    }

    @ViewBuilder private var revealOptions: some View {
        if utility.settings().rehideMode == .timed {
            LabeledContent {
                HStack(spacing: 10) {
                    Slider(value: utility.bind(\.rehideSeconds), in: MenuBarSettings.rehideRange)
                        .frame(width: 160)
                    ValueText(text: SettingsStore.seconds(utility.settings().rehideSeconds))
                }
            } label: {
                SettingLabel(title: "Delay after clicking or scrolling",
                    subtitle: "Deliberate reveals use this timer. Hover has its own delay.")
            }
        }
        if utility.settings().revealOnHover {
            MenuBarHoverTimingControls(utility: utility)
        }
        Toggle(isOn: utility.bind(\.revealOnScroll)) {
            SettingLabel(title: "Scroll over the bar",
                subtitle: "A swipe or a scroll wheel anywhere on the menu bar.")
        }
        Picker(selection: utility.bind(\.revealStyle)) {
            Text("On the bar").tag(MenuBarSettings.RevealStyle.inline)
            Text(SurfaceWords.hiddenItemsList).tag(MenuBarSettings.RevealStyle.bar)
        } label: {
            SettingLabel(title: "Show hidden items in",
                subtitle:
                    "Reveal items in place, or in a separate row below the menu bar. Items that do not fit always use the \(SurfaceWords.hiddenItemsList)."
            )
        }
        .pickerStyle(.segmented)
        .padding(.vertical, SettingsMetrics.rowPadding)
        // Apps switched off by macOS only ever open from the list.
        .disabled(utility.switchesStand)
        Toggle(isOn: utility.bind(\.hideShownWhileRevealing)) {
            SettingLabel(title: "Only show hidden items when opened",
                subtitle: "Show only hidden items while a reveal is open.")
        }
        Toggle(isOn: utility.bind(\.showForUpdates)) {
            SettingLabel(title: "Show items when they update",
                subtitle: utility.switchesStand
                    ? "Not available while macOS’s switches hide the apps." : showForUpdatesNote)
        }
        .disabled(utility.switchesStand)
        LabeledContent {
            Button("Open " + SurfaceWords.hiddenItemsList) { utility.bar.toggle() }
                .controlSize(.small)
                .help(
                    "For keyboard search, choose \(SurfaceWords.hiddenItemsList) under Reveal style and use the Show Hidden Items shortcut. Escape clears the filter."
                )
        } label: {
            SettingLabel(title: SurfaceWords.hiddenItemsList,
                subtitle: "Open hidden menu bar items from a row of tiles.")
        }
        MenuBarItemBarAnchorRow(utility: utility)
        if utility.glyphsNeedScreenRecording {
            CardNote(
                "Tiles show app icons because Screen Recording is off. With it, each tile is the item's own glyph, photographed while it was still drawn.",
                symbol: "photo")
        }


    }

    @ViewBuilder private var displayRules: some View {
        Toggle(isOn: utility.bind(\.hideUnderNotch)) {
            SettingLabel(title: "Keep items out of the notch",
                subtitle:
                    "Move items covered by the notch into the hidden section so you can reach them in the \(SurfaceWords.hiddenItemsList)."
            )
        }
        Toggle(isOn: utility.bind(\.hideOnMenuOverlap)) {
            SettingLabel(title: "Hide items under app menus",
                subtitle: "Hide items covered by the front app's menus. They remain available in the \(SurfaceWords.hiddenItemsList).")
        }

    }

    @ViewBuilder private var covers: some View {
        if hideable.isEmpty {
            let message = utility.accessibilityGranted
                ? "No menu bar items are listed yet."
                : "Allow Accessibility to choose individual menu bar items."
            CardNote(message, symbol: "info.circle")
                .modifier(FeatureRowAnchor(title: SettingsWords.hideItemsInPlace))
        } else {
            SettingsInformationRow(title: SettingsWords.hideItemsInPlace,
                                   subtitle: "Choose which listed items to hide without dragging them.")
            ForEach(hideable, id: \.id) { item in overrideRow(item) }
        }
        Toggle(isOn: utility.bind(\.barUnderlay)) {
            SettingLabel(title: "Tint the whole bar",
                subtitle: "Apply the background and tint across the menu bar on every display.")
        }
        appearanceControls
            .cardHeading()
    }

    @ViewBuilder private var customSpacing: some View {
        LabeledContent {
            HStack(spacing: 10) {
                Slider(
                    value: utility.itemSpacingBinding,
                    in: MenuBarSettings.itemSpacingRange, step: 1
                )
                .frame(width: 160)
                ValueText(
                    text: utility.settings().itemSpacing > 0
                        ? "\(utility.settings().itemSpacing) pt" : "System")
            }
        } label: {
            SettingLabel(title: "Custom spacing",
                subtitle: "Set an exact gap between menu bar items, in points.")
        }
        if let error = utility.spacingError {
            MenuBarSpacingFailureRow(message: error, retry: utility.retrySpacing)
        }
        MenuBarSpacingRelaunchRow(utility: utility)
    }

    @ViewBuilder private var diagnostics: some View {
        SettingsInformationRow(title: "What JR-Bar sees", subtitle: "Check which items the menu bar reports.")
        if !utility.accessibilityGranted && utility.hidingStatus.fix != .openAccessibility {
            SettingsRow("Accessibility", subtitle: "Allow JR-Bar to list and open items here.") {
                Button("Open Settings…") { utility.openAccessibilitySettings() }
            }
        }
        if utility.dividerHintShown {
            MenuBarDividerHint { utility.dismissDividerHint() }
                .padding(.bottom, SettingsMetrics.xs)
        }
        if let suggestions = utility.suggestionsContent {
            MenuBarSuggestionsPanel(content: suggestions,
                                    onForget: { utility.forgetSuggestion($0) },
                                    onRecheck: {
                                        MenuBarItemLister.noteBarActivity()
                                        if !utility.running { utility.refreshListing() }
                                    })
                .padding(.bottom, SettingsMetrics.xs)
        }
        MenuBarInventoryNotice(state: utility.inventoryState)
        if utility.running {
            MenuBarDividerReadoutView(readout: utility.dividerReadout)
        }
    }

    /// Who hides, how the picks get made, and the bar-wide overlays —
    /// everything that is not the model itself, folded away in Advanced.
    @ViewBuilder
    private var managerControls: some View {
        LabeledContent {
            Text(utility.engineLine)
                .font(.callout)
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .multilineTextAlignment(.trailing)
        } label: {
            SettingsInformationRow(title: "Hiding items", subtitle: "What is hiding menu bar items right now.")
        }
        if !utility.runningRivals.isEmpty {
            rivalsGuard
        }
        HStack(spacing: SettingsMetrics.s) {
            Menu("Hide all") {
                Button("For 5 minutes") { utility.hideAllListed(for: 5 * 60) }
                Button("For an hour") { utility.hideAllListed(for: 60 * 60) }
            } primaryAction: {
                utility.hideAllListed()
            }
            .controlSize(.small)
            .fixedSize()
            .help("Hide every item temporarily. Restore returns to your saved choices.")
            .accessibilityLabel("Hide all menu bar items")
            Menu("Show everything") {
                Button("For 5 minutes") { utility.showEverythingNow(for: 5 * 60) }
                Button("For an hour") { utility.showEverythingNow(for: 60 * 60) }
            } primaryAction: {
                utility.showEverythingNow()
            }
            .controlSize(.small)
            .fixedSize()
            .help("Show every hidden item temporarily. Your saved choices stay unchanged.")
            .accessibilityLabel("Show everything on the menu bar")
            if utility.activeOverlay != nil {
                Button("Restore") { utility.restoreCuratedBar() }
                    .controlSize(.small)
                    .help("Back to your own picks")
                Button("Keep") { utility.keepOverlay() }
                    .controlSize(.small)
                    .help(utility.activeOverlay == .hideEverything
                          ? "Make it stick: every listed app becomes Hidden"
                          : "Make it stick: every app becomes Shown and your hidden picks are cleared")
            }
        }
        .padding(.vertical, SettingsMetrics.xs)
    }

    /// Another manager running beside ours: say what it costs and offer
    /// the two ways out — never automatic.
    @ViewBuilder
    private var rivalsGuard: some View {
        ForEach(utility.runningRivals, id: \.name) { rival in
            HStack(spacing: SettingsMetrics.s) {
                CardNote("\(rival.name) is also managing the menu bar. Its hiding can undo JR-Bar's choices.",
                         symbol: "exclamationmark.triangle.fill", tint: .orange)
                Spacer(minLength: SettingsMetrics.s)
                if rival.handoff != nil {
                    Button("Hand over") { utility.handOver(to: rival) }
                        .controlSize(.small)
                        .help("Let \(rival.name) render the bar; JR-Bar's engine parks")
                }
                Button("Quit \(rival.name)") { utility.quitRival(rival) }
                    .controlSize(.small)
            }
        }
    }

    /// What "show for updates" can honestly promise on this engine, and
    /// which items it listens to.
    private var showForUpdatesNote: String {
        let watched = utility.settings().curation.updateWatch.count
        let scope = watched == 0
            ? "Every hidden item counts until you mark some with Show When It Changes in a tile's menu."
            : "Only the \(watched == 1 ? "item" : "\(watched) items") marked Show When It Changes interrupt."
        return "Reveal a hidden item briefly when it changes. " + scope
    }

    private var hideable: [MenuBarItem] {
        utility.listedItems.filter { !MenuBarItemLister.isProtected($0) }
    }

    private func overrideRow(_ item: MenuBarItem) -> some View {
        VStack(alignment: .leading, spacing: SettingsMetrics.xs) {
            LabeledContent {
                Picker(selection: Binding(
                    get: { utility.effectiveSection(for: item) },
                    set: { utility.setCoverOverride($0, for: item.id) }
                )) {
                    Text("By position").tag(MenuBarItemSection.shown)
                    Text("Hide here").tag(MenuBarItemSection.hidden)
                    Text("Always hide").tag(MenuBarItemSection.alwaysHidden)
                } label: { EmptyView() }
                .labelsHidden()
                .pickerStyle(.segmented)
                .fixedSize()
            } label: {
                HStack(spacing: 8) {
                    Image(nsImage: item.owner?.icon ?? NSImage())
                        .resizable()
                        .frame(width: 14, height: 14)
                    Text(item.title.map { "\(item.displayName) · \($0)" } ?? item.displayName)
                        .font(.callout)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
            }
            LabeledContent {
                TextField("Optional", text: Binding(
                    get: { utility.listedItems.first { $0.id == item.id }?.searchName ?? "" },
                    set: { utility.setSearchName($0, for: item) }))
                    .textFieldStyle(.roundedBorder)
                    .accessibilityLabel("Search name for " +
                        (item.title.map { "\(item.displayName) · \($0)" } ?? item.displayName))
                    .disabled(utility.searchNameKey(for: item) == nil)
            } label: {
                SettingLabel(title: "Search name", subtitle: "Find this item by that name in the \(SurfaceWords.hiddenItemsList).")
            }
            if utility.searchNameKey(for: item) == nil {
                Text("This item does not expose a unique stable identity.")
                    .font(JRBarTokens.TypeStyle.caption.font)
                    .foregroundStyle(JRBarTokens.Ink.secondary)
            }
        }
    }

    /// The desk the Mac sits at — its set of displays — and the profile
    /// the bar takes each time that set arrives, plus the other desks it
    /// remembers.
    @ViewBuilder
    private var deskProfileEditor: some View {
        let profiles = utility.settings().profiles
        let desks = utility.settings().curation.deskProfiles
        if let desk = utility.currentDesk, !profiles.isEmpty || !desks.isEmpty {
            LabeledContent {
                Picker(selection: Binding(
                    get: { desks.first { $0.key == desk.key }?.profileID ?? "" },
                    set: { utility.setProfileForCurrentDesk($0) })) {
                    Text("No change").tag("")
                    Text(MenuBarProfiles.noneName).tag(MenuBarProfiles.noneID)
                    ForEach(profiles) { profile in
                        Text(profile.name).tag(profile.id)
                    }
                } label: { EmptyView() }
                .labelsHidden()
                .fixedSize()
            } label: {
                SettingLabel(title: "Profile at this desk",
                             subtitle: "\(desk.name). Applied when this set of displays changes. A profile you choose by hand stays until then.")
            }
            ForEach(desks.filter { $0.key != desk.key }, id: \.key) { other in
                LabeledContent {
                    HStack(spacing: 6) {
                        Text(profileName(other.profileID))
                            .font(.callout)
                            .foregroundStyle(JRBarTokens.Ink.secondary)
                        Button { utility.forgetDesk(key: other.key) } label: {
                            Image(systemName: "minus.circle")
                        }
                        .buttonStyle(.borderless)
                        .controlSize(.small)
                        .help("Forget this desk")
                        .accessibilityLabel("Forget this desk")
                    }
                } label: {
                    SettingLabel(title: other.name, subtitle: "Use this layout at the saved desk.")
                }
            }
        }
    }

    private func profileName(_ id: String) -> String {
        if id == MenuBarProfiles.noneID { return MenuBarProfiles.noneName }
        return utility.settings().profiles.first { $0.id == id }?.name ?? "—"
    }

    /// One row per attached display: which profile the bar takes while
    /// the pointer is on it.
    @ViewBuilder
    private var displayProfileEditor: some View {
        let screens = NSScreen.screens
        if screens.count > 1 {
            SettingLabel(title: "Profile per display",
                         subtitle: "Use this profile while the pointer is on this display.")
            ForEach(screens, id: \.self) { screen in
                if let key = (screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.stringValue {
                    LabeledContent {
                        Picker(selection: Binding(
                            get: { utility.settings().displayProfiles[key] ?? "" },
                            set: { utility.setDisplayProfile($0, displayKey: key) })) {
                            Text("No change").tag("")
                            ForEach(utility.settings().profiles) { profile in
                                Text(profile.name).tag(profile.id)
                            }
                        } label: { EmptyView() }
                        .labelsHidden()
                        .fixedSize()
                    } label: {
                        SettingLabel(title: screen.localizedName, subtitle: "Use this profile while the display is connected.")
                    }
                }
            }
        }
    }

    /// The cover's look — only overrides draw one.
    @ViewBuilder
    private var appearanceControls: some View {
        LabeledContent {
            Picker(selection: utility.bind(\.coverMaterial)) {
                Text("Match the menu bar").tag(MenuBarSettings.CoverMaterial.blend)
                Text("Menu").tag(MenuBarSettings.CoverMaterial.menu)
                Text("HUD").tag(MenuBarSettings.CoverMaterial.hud)
                Text("Popover").tag(MenuBarSettings.CoverMaterial.popover)
                Text("Sheet").tag(MenuBarSettings.CoverMaterial.sheet)
            } label: { EmptyView() }
            .labelsHidden()
            .pickerStyle(.menu)
            .fixedSize()
        } label: {
            SettingLabel(title: SettingsWords.hiddenItemBackground,
                         subtitle: "Choose the background where items are hidden.")
        }
        Toggle(isOn: utility.bindCoverTintEnabled()) {
            SettingLabel(title: "Tint hidden areas", subtitle: "Add color behind hidden items.")
        }
        if !utility.settings().coverTint.isEmpty {
            LabeledContent {
                ColorPicker(selection: utility.bindCoverTintColor(), supportsOpacity: false) {
                    EmptyView()
                }
                .labelsHidden()
                .controlSize(.small)
            } label: {
                SettingLabel(title: "Tint color", subtitle: "The color behind hidden items.")
            }
            LabeledContent {
                HStack(spacing: 10) {
                    Slider(value: utility.bind(\.coverTintOpacity), in: 0...1)
                        .frame(width: 160)
                    ValueText(text: "\(UsageNumber.roundedPercent(utility.settings().coverTintOpacity * 100))")
                }
            } label: {
                SettingLabel(title: "Tint strength", subtitle: "How strongly the tint shows through.")
            }
        }
        LabeledContent {
            HStack(spacing: 10) {
                Slider(value: utility.bind(\.coverRoundness),
                       in: MenuBarSettings.coverRoundnessRange)
                    .frame(width: 160)
                ValueText(text: "\(Int(clampingFinite: utility.settings().coverRoundness) ?? 0) pt")
            }
        } label: {
            SettingLabel(title: "Rounded ends", subtitle: "Set how rounded the ends of hidden areas look.")
        }
        Toggle(isOn: utility.bind(\.showCoverSeparator)) {
            SettingLabel(title: "Edge separators", subtitle: "Draw a line at the ends of hidden areas.")
        }
    }
}

/// The Profiles rows: which profile is laid over your bar, a name field
/// that saves the current look, and — for the active profile — the
/// editor for what it changes. A profile is a delta over your bar plus
/// a look: switching swaps the layer, so nothing you picked for your
/// bar is ever rewritten.
private struct MenuBarRehidePicker: View {
    let utility: MenuBarUtility

    private enum Choice: Hashable {
        case seconds(Double), clickAway, switchApps
    }

    private var choice: Choice {
        let settings = utility.settings()
        switch settings.rehideMode {
        case .timed: return .seconds(settings.rehideSeconds)
        case .untilClick: return .clickAway
        case .focusChange: return .switchApps
        }
    }

    var body: some View {
        let seconds = utility.settings().rehideSeconds
        let durations = Set([3, 10, seconds]).sorted()
        // A closure, not the method: Swift 6.3.3 crashes on a method-reference setter.
        let selection = Binding(get: { choice }, set: { value in select(value) })
        LabeledContent {
            Picker("Hide again after", selection: selection) {
                ForEach(durations, id: \.self) { value in
                    Text(SettingsStore.seconds(value)).tag(Choice.seconds(value))
                }
                Text("When I click away").tag(Choice.clickAway)
                Text("When I switch apps").tag(Choice.switchApps)
            }
            .labelsHidden().pickerStyle(.menu)
        } label: {
            SettingLabel(title: "Hide again after", subtitle: "Applies when you click or scroll to show items.")
        }
    }

    private func select(_ choice: Choice) {
        utility.update {
            switch choice {
            case .seconds(let seconds):
                $0.rehideMode = .timed
                $0.rehideSeconds = seconds
            case .clickAway:
                $0.rehideMode = .untilClick
            case .switchApps:
                $0.rehideMode = .focusChange
            }
        }
    }
}

private struct MenuBarProfilesControls: View {
    let utility: MenuBarUtility
    /// The save/rename field.
    @ViewState private var nameDraft = ""
    @ViewState private var showEditor = false

    var body: some View {
        SettingsInformationRow(title: "Profiles",
                     subtitle: "A look plus what it changes about your bar. Apps you hide on your bar stay hidden in every profile that doesn't say otherwise.")
            .cardHeading()

        LabeledContent {
            Picker(selection: Binding(
                get: { utility.activeProfileID },
                set: { utility.applyProfile(id: $0) })) {
                Text(MenuBarProfiles.noneName).tag(MenuBarProfiles.noneID)
                ForEach(utility.settings().profiles) { profile in
                    Text(profile.name).tag(profile.id)
                }
            } label: { EmptyView() }
            .labelsHidden()
            .pickerStyle(.menu)
            .fixedSize()
        } label: {
            SettingLabel(title: "Active",
                         subtitle: "Apply this profile's appearance and item choices. Also available from the icon's menu.")
        }

        LabeledContent {
            HStack(spacing: 6) {
                TextField("Name", text: $nameDraft, prompt: Text("Name"))
                    .labelsHidden()
                    .multilineTextAlignment(.leading)
                    .textFieldStyle(.roundedBorder)
                    .frame(width: 120)
                Button("Save") {
                    if let id = utility.saveProfileAs(nameDraft) {
                        utility.applyProfile(id: id)
                        nameDraft = ""
                        showEditor = true
                    }
                }
                .controlSize(.small)
                .disabled(MenuBarProfiles.validName(nameDraft) == nil)
            }
        } label: {
            SettingLabel(title: "Save current look as",
                         subtitle: "Save the current cover, reveal and spacing choices as a profile.")
        }

        if let profile = MenuBarProfiles.activeProfile(in: utility.settings()) {
            let canRename = MenuBarProfiles.canRename(id: profile.id, to: nameDraft,
                                                      in: utility.settings())
            HStack(spacing: 8) {
                Button("Rename to field") {
                    utility.renameProfile(id: profile.id, to: nameDraft)
                }
                .controlSize(.small)
                .disabled(!canRename)
                Button("Delete") {
                    utility.deleteProfile(id: profile.id)
                }
                .controlSize(.small)
                Spacer(minLength: 0)
            }
            if MenuBarProfiles.validName(nameDraft) != nil && !canRename {
                Text("Another profile already uses this name. Choose a different name to rename.")
                    .font(JRBarTokens.TypeStyle.caption.font)
                    .foregroundStyle(JRBarTokens.Ink.secondary)
            }
            DisclosureGroup(isExpanded: $showEditor) {
                VStack(alignment: .leading, spacing: 2) {
                    if utility.profileSubjects.isEmpty {
                        Text("Allow Accessibility to choose which menu bar items this profile changes.")
                            .font(.callout)
                            .foregroundStyle(JRBarTokens.Ink.secondary)
                    }
                    ForEach(utility.profileSubjects) { subject in
                        profileRow(subject, profile: profile)
                    }
                }
                .padding(.top, 4)
            } label: {
                SettingLabel(title: "What “\(profile.name)” changes",
                             subtitle: "“Your bar” follows your own picks; anything else holds only while this profile is active.")
            }
        }
    }

    private func profileRow(_ subject: MenuBarProfileSubject,
                            profile: MenuBarSettings.Profile) -> some View {
        LabeledContent {
            Picker(selection: Binding<MenuBarItemSection?>(
                get: { profile.sections[subject.key] },
                set: { section in
                    utility.setProfileDelta(section, forItem: subject.key, profileID: profile.id)
                })) {
                Text("Your bar").tag(MenuBarItemSection?.none)
                Text("By position").tag(MenuBarItemSection?.some(.shown))
                Text("Hide here").tag(MenuBarItemSection?.some(.hidden))
                Text("Always hide").tag(MenuBarItemSection?.some(.alwaysHidden))
            } label: { EmptyView() }
            .labelsHidden()
            .pickerStyle(.menu)
            .fixedSize()
        } label: {
            HStack(spacing: 8) {
                Image(nsImage: subject.item.owner?.icon ?? NSImage())
                    .resizable()
                    .frame(width: 14, height: 14)
                Text(subject.title)
                    .font(.callout)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }
        }
    }
}

struct MenuBarRuleProfilePicker: View {
    @Binding var selection: MenuBarRuleProfileSelection
    let settings: MenuBarSettings
    let allowsNoProfile: Bool

    var body: some View {
        let resolution = selection.resolve(in: settings)
        let available = resolution.isAvailable && (allowsNoProfile || resolution.name != nil)
        VStack(alignment: .leading, spacing: 4) {
            Picker("Profile", selection: $selection) {
                if allowsNoProfile {
                    Text("No profile").tag(MenuBarRuleProfileSelection.noProfile)
                } else if selection == .noProfile {
                    Text("Choose a profile").tag(MenuBarRuleProfileSelection.noProfile).disabled(true)
                }
                Text(MenuBarProfiles.noneName).tag(MenuBarRuleProfileSelection.none)
                if case .saved(let id) = selection,
                   !settings.profiles.contains(where: { $0.id == id }) {
                    Text("Unavailable").tag(selection).disabled(true)
                }
                ForEach(settings.profiles) { profile in
                    let choice = MenuBarRuleProfileSelection.saved(id: profile.id)
                    Text(profile.name).tag(choice).disabled(!choice.resolve(in: settings).isAvailable)
                }
            }
            .labelsHidden()
            .pickerStyle(.menu)
            if !available {
                Text("Choose another profile to add this rule.")
                    .font(JRBarTokens.TypeStyle.caption.font)
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: 200, alignment: .leading)
    }
}

/// The "while" rules: a level that holds a layer, a scene or the agents'
/// quiet for exactly as long as it lasts — one rule instead of a fragile
/// pair, and nothing it did outlives it.
private struct MenuBarWhileRulesControls: View {
    let utility: MenuBarUtility

    @ViewState private var conditionKind = "mic"
    @ViewState private var negated = false
    @ViewState private var bundleID = ""
    @ViewState private var ssid = ""
    @ViewState private var percent = 20
    @ViewState private var startHour = 9
    @ViewState private var endHour = 17
    @ViewState private var barEffect = "quiet"
    @ViewState private var profileSelection = MenuBarRuleProfileSelection.noProfile
    @ViewState private var scene = ""
    @ViewState private var quietAgents = false

    var body: some View {
        let rules = utility.settings().curation.stateRules
        SettingsInformationRow(title: "While a condition holds",
                     subtitle: "Apply these choices while a condition holds, then restore your saved choices.")
            .cardHeading()
        ForEach(rules) { rule in
            HStack(spacing: 8) {
                Toggle(isOn: Binding(
                    get: { rule.enabled },
                    set: { utility.setStateRule(id: rule.id, enabled: $0) }
                )) {
                    Text(rule.summary)
                        .font(.callout)
                        .lineLimit(2)
                }
                Button { utility.deleteStateRule(id: rule.id) } label: {
                    Image(systemName: "minus.circle")
                }
                .buttonStyle(.borderless)
                .controlSize(.small)
                .accessibilityLabel("Remove rule")
            }
        }
        let holding = utility.holdingStateRules
        if !holding.isEmpty {
            Text("Holding now: " + holding.map(\.condition.label).joined(separator: "; "))
                .font(JRBarTokens.TypeStyle.caption.font)
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }

        VStack(alignment: .leading, spacing: SettingsMetrics.s) {
            FlowLayout(spacing: SettingsMetrics.s) {
                RuleWord("While")
                Toggle("When the condition is false", isOn: $negated)
                    .toggleStyle(.switch)
                    .controlSize(.small)
                    .help("Apply the rule while the condition is false, such as while away from a Wi-Fi network.")
                Picker(selection: $conditionKind) {
                    Text("Microphone is live").tag("mic")
                    Text("A Focus is on").tag("focus")
                    Text("Screen is locked").tag("locked")
                    Text("On battery").tag("battery")
                    Text("Battery at or below…").tag("battLow")
                    Text("On Wi-Fi…").tag("wifi")
                    Text("App is in front…").tag("front")
                    Text("App is running…").tag("running")
                    Text("Between hours…").tag("time")
                    Text("Lid is closed").tag("lid")
                    Text("External display attached").tag("display")
                    Divider()
                    Text("Agents are working").tag("working")
                    Text("An agent needs you").tag("asking")
                    Text("Agents are idle").tag("idle")
                    Text("Usage headroom at or below…").tag("quota")
                    Text("SidePulse is connected").tag("sidePulse")
                } label: { EmptyView() }
                .labelsHidden()
                .pickerStyle(.menu)
                .fixedSize()
                if conditionKind == "front" || conditionKind == "running" {
                    MenuBarRuleAppPicker(selection: $bundleID)
                }
                if conditionKind == "wifi" {
                    TextField("network name", text: $ssid)
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 110)

                    Button("Use current network") { utility.useCurrentWiFiName { ssid = $0 } }
                        .controlSize(.small)
                        .disabled(utility.requestingWiFiRuleAccess)
                }
                if conditionKind == "battLow" || conditionKind == "quota" {
                    Stepper("\(percent)%", value: $percent, in: 1...100)
                        .fixedSize().help("The battery or usage percentage that starts the rule.")
                }
                if conditionKind == "time" {
                    Stepper("From \(startHour):00", value: $startHour, in: 0...23)
                        .fixedSize().help("The first hour of the rule, using the 24-hour clock.")
                    Text("to").font(.callout)
                    Stepper("Until \(endHour):00", value: $endHour, in: 0...24)
                        .fixedSize().help("The hour the rule ends, using the 24-hour clock.")
                }
            }

            FlowLayout(spacing: SettingsMetrics.s) {
                RuleWord("Hold")
                Picker(selection: $barEffect) {
                    Text(MenuBarOptionWords.hideAllWhileActiveTitle).tag("quiet")
                    Text("Show everything").tag("show")
                    Text("Leave the bar").tag("none")
                } label: { EmptyView() }
                .labelsHidden()
                .pickerStyle(.menu)
                .fixedSize()
                MenuBarRuleProfilePicker(selection: $profileSelection,
                                         settings: utility.settings(), allowsNoProfile: true)
                .help("A profile laid over your bar while the rule holds")
            }
            FlowLayout(spacing: SettingsMetrics.s) {
                Picker(selection: $scene) {
                    Text("Lights as they are").tag("")
                    ForEach(EffectScene.allCases) { scene in
                        Text("\(scene.label) scene").tag(scene.rawValue)
                    }
                } label: { EmptyView() }
                .labelsHidden()
                .pickerStyle(.menu)
                .fixedSize()
                .help("Use this light scene while the rule holds, then restore yours.")
                Toggle("Quiet agents", isOn: $quietAgents)
                    .toggleStyle(.switch)
                    .controlSize(.small)
                    .help("The background service's quiet hours while the rule holds, ended after")
                Button("Add") { addRule() }
                    .controlSize(.small)
                    .disabled(!draftValid || (conditionKind == "wifi" && utility.requestingWiFiRuleAccess))
            }
            if conditionKind == "wifi" || (utility.wifiRuleAccessMessage != nil && rules.contains(where: { $0.condition.readsWiFiName })) {
                MenuBarWiFiRuleAccessNote(message: utility.wifiRuleAccessMessage)
            }
        }
        .padding(SettingsMetrics.s + 2)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(InsetPanel())
        .padding(.top, SettingsMetrics.xs)
    }

    private var effects: [MenuBarRuleEffect] {
        var out: [MenuBarRuleEffect] = []
        switch barEffect {
        case "quiet": out.append(.quietBar)
        case "show": out.append(.showEverything)
        default: break
        }
        if let name = profileSelection.resolve(in: utility.settings()).name {
            out.append(.useProfile(name: name))
        }
        if !scene.isEmpty { out.append(.ledScene(scene: scene)) }
        if quietAgents { out.append(.quietAgents) }
        return out
    }

    private var draftValid: Bool {
        guard profileSelection.resolve(in: utility.settings()).isAvailable else { return false }
        if (conditionKind == "front" || conditionKind == "running") && bundleID.isEmpty { return false }
        if conditionKind == "wifi" && ssid.trimmingCharacters(in: .whitespaces).isEmpty { return false }
        return !effects.isEmpty
    }

    private func addRule() {
        guard draftValid else { return }
        let condition: MenuBarCondition
        switch conditionKind {
        case "focus": condition = .focusOn
        case "locked": condition = .screenLocked
        case "battery": condition = .onBattery
        case "battLow": condition = .batteryAtOrBelow(percent: min(100, max(1, percent)))
        case "wifi": condition = .wifiIs(ssid: ssid.trimmingCharacters(in: .whitespaces))
        case "front": condition = .appFrontmost(bundleID: bundleID)
        case "running": condition = .appRunning(bundleID: bundleID)
        case "time": condition = .timeBetween(startMinute: min(23, max(0, startHour)) * 60,
                                              endMinute: min(24, max(0, endHour)) * 60 % 1440)
        case "lid": condition = .lidClosed
        case "display": condition = .externalDisplay
        case "working": condition = .agentsWorking
        case "asking": condition = .agentNeedsYou
        case "idle": condition = .agentsIdle
        case "quota": condition = .quotaAtOrBelow(percent: min(100, max(1, percent)))
        case "sidePulse": condition = .sidePulseConnected
        default: condition = .microphoneLive
        }
        utility.addStateRule(MenuBarStateRule(condition: condition, negated: negated,
                                              effects: effects))
        // Focus reads through INFocusStatusCenter — the add is the
        // explicit user action the consent prompt is allowed to ride.
        if condition == .focusOn {
            MenuBarSystemTriggerSource.requestFocusAuthorization { _ in }
        }
    }
}

/// The Automate rows: the ⌘⇧K command bar, the global hotkeys, the
/// trigger rules, and a word on ordering the bar — the actions half of the
/// utility, each row landing on `MenuBarActions` through the utility.
private struct MenuBarAutomationControls: View {
    let utility: MenuBarUtility

    /// The add-rule draft: trigger kind + its parameter, action kind +
    /// its parameter. `ViewState` is `SwiftUICore.State` — the CLT
    /// toolchain ships no SwiftUIMacros plugin, so plain `@State`
    /// cannot appear here.
    @ViewState private var triggerKind = "unlock"
    @ViewState private var triggerBundleID = ""
    @ViewState private var triggerSSID = ""
    @ViewState private var triggerHour = 9
    @ViewState private var triggerMinute = 0
    @ViewState private var triggerPercent = 20
    @ViewState private var actionKind = "hideAll"
    @ViewState private var actionProfileSelection = MenuBarRuleProfileSelection.none
    @ViewState private var actionSeconds = 4.0
    @ViewState private var actionScript = ""
    @ViewState private var actionMinutes = 60

    /// The button names the key that opens the palette — whatever the
    /// Shortcuts page bound it to, or nothing once it is switched off.
    private var commandBarTitle: String {
        guard let bound = utility.resolvedHotkeyBindings().first(where: { $0.action == .commandBar }),
              bound.enabled else { return "Open" }
        return "Open (" + bound.displayString + ")"
    }

    var body: some View {
        LabeledContent {
            Button(commandBarTitle) { utility.openCommandBar() }
                .controlSize(.small)
        } label: {
            SettingLabel(title: SurfaceWords.palette,
                         subtitle: "Find asks, sessions, menu bar items and app commands by typing their names.")
        }

        // The keys themselves are set on Shortcuts, their one home: each
        // has a recorder there, and this card only says where.
        LabeledContent {
            Button("Open Shortcuts") { utility.onOpenShortcuts?() }
                .buttonStyle(.link)
        } label: {
            SettingLabel(title: "Keyboard shortcuts",
                         subtitle: "\(utility.resolvedHotkeyBindings().filter(\.enabled).count) of \(utility.resolvedHotkeyBindings().count) on. Record or switch them off on Shortcuts.")
        }

        if !utility.failedHotkeyActions.isEmpty {
            Text("macOS refused to register: \(utility.failedHotkeyActions.map { hotkeyTitle($0) }.sorted().joined(separator: ", ")). The keys likely belong to another app.")
                .font(.callout)
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }

        rulesSection
        MenuBarWhileRulesControls(utility: utility)
        orderNote
    }

    private func hotkeyTitle(_ action: MenuBarHotkeyAction) -> String {
        switch action {
        case .toggleReveal: return "Toggle hidden items"
        case .revealAlwaysHidden: return "Reveal always-hidden items"
        case .hideAll: return "Hide all"
        case .showAll: return "Show all"
        case .commandBar: return "Command bar"
        case .nextProfile: return "Next profile"
        case .previousProfile: return "Previous profile"
        }
    }

    // MARK: Rules

    @ViewBuilder
    private var rulesSection: some View {
        let rules = utility.settings().triggerRules
        SettingsInformationRow(title: "Rules",
                     subtitle: "Run an action when the chosen event happens.")
            .cardHeading()
        ForEach(rules) { rule in
            HStack(spacing: 8) {
                Toggle(isOn: Binding(
                    get: { rule.enabled },
                    set: { utility.setTriggerRule(id: rule.id, enabled: $0) }
                )) {
                    Text(rule.summary)
                        .font(.callout)
                        .lineLimit(2)
                }
                Button { utility.deleteTriggerRule(id: rule.id) } label: {
                    Image(systemName: "minus.circle")
                }
                .buttonStyle(.borderless)
                .controlSize(.small)
                .accessibilityLabel("Remove rule")
            }
        }

        VStack(alignment: .leading, spacing: SettingsMetrics.s) {
            FlowLayout(spacing: SettingsMetrics.s) {
                RuleWord("When")
                Picker(selection: $triggerKind) {
                    Text("Screen locks").tag("lock")
                    Text("Screen unlocks").tag("unlock")
                    Text("App activates").tag("app")
                    Text("Time of day").tag("time")
                    Text("Charger in").tag("acOn")
                    Text("Charger out").tag("acOff")
                    Text("Battery falls to…").tag("battLow")
                    Text("Battery rises past…").tag("battHigh")
                    Text("Wi-Fi joins").tag("wifiJoin")
                    Text("Wi-Fi changes").tag("wifiAny")
                    Text("Wi-Fi drops").tag("wifiLeft")
                    Text("Mic goes live").tag("micOn")
                    Text("Mic goes quiet").tag("micOff")
                    Text("Focus turns on").tag("focusOn")
                    Text("Focus turns off").tag("focusOff")
                    Divider()
                    Text("App launches").tag("appLaunch")
                    Text("App quits").tag("appQuit")
                    Text("Display connects").tag("displayOn")
                    Text("Display disconnects").tag("displayOff")
                    Text("Lid closes").tag("lidClosed")
                    Text("Lid opens").tag("lidOpened")
                    Divider()
                    Text("Agents start working").tag("agentsWork")
                    Text("An agent needs you").tag("agentAsk")
                    Text("Agents finish").tag("agentsDone")
                    Text("Usage headroom falls to…").tag("quotaLow")
                    Text("SidePulse connects").tag("sidePulseOn")
                    Text("SidePulse disconnects").tag("sidePulseOff")
                } label: { EmptyView() }
                .labelsHidden()
                .pickerStyle(.menu)
                .fixedSize()
                if Self.appTriggerKinds.contains(triggerKind) {
                    MenuBarRuleAppPicker(selection: $triggerBundleID)
                }
                if triggerKind == "wifiJoin" {
                    TextField("network name", text: $triggerSSID)
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 110)
                }
                if triggerKind == "time" {
                    Stepper("Hour \(triggerHour)", value: $triggerHour, in: 0...23)
                        .fixedSize().help("The hour to run the rule, using the 24-hour clock.")
                    Stepper("Minute \(triggerMinute)", value: $triggerMinute, in: 0...59)
                        .fixedSize().help("The minute to run the rule.")
                }
                if triggerKind == "battLow" || triggerKind == "battHigh" || triggerKind == "quotaLow" {
                    Stepper("\(triggerPercent)%", value: $triggerPercent, in: 1...100)
                        .fixedSize().help("Run the rule when this percentage is crossed.")
                }
            }

            FlowLayout(spacing: SettingsMetrics.s) {
                RuleWord("Then")
                Picker(selection: $actionKind) {
                    Text("Apply profile").tag("profile")
                    Text("Hide all").tag("hideAll")
                    Text("Show all").tag("showAll")
                    Text("Reveal for…").tag("reveal")
                    Text("Run script").tag("script")
                    Divider()
                    Text("Keep awake for…").tag("awake")
                    Text("Keep awake until released").tag("awakeHold")
                    Text("Let the Mac sleep").tag("awakeOff")
                } label: { EmptyView() }
                .labelsHidden()
                .pickerStyle(.menu)
                .fixedSize()
                if actionKind == "profile" {
                    MenuBarRuleProfilePicker(selection: $actionProfileSelection,
                                             settings: utility.settings(), allowsNoProfile: false)
                }
                if actionKind == "reveal" {
                    Stepper("\(actionSeconds.formatted(.number.precision(.fractionLength(0...1)))) seconds", value: $actionSeconds,
                            in: 1...Double.greatestFiniteMagnitude, step: 1)
                        .fixedSize().help("How long hidden items stay revealed.")
                }
                if actionKind == "script" {
                    TextField("command", text: $actionScript)
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 160)
                }
                if actionKind == "awake" {
                    Stepper("\(actionMinutes) minutes", value: $actionMinutes,
                            in: 1...MenuBarTriggerAction.holdAwakeMaxMinutes)
                        .fixedSize().help("How long this rule keeps the Mac awake.")
                }
                Button("Add rule") { addRule() }
                    .controlSize(.small)
                    .disabled(!ruleDraftValid || (needsWiFiName && utility.requestingWiFiRuleAccess))
            }
            if needsWiFiName { MenuBarWiFiRuleAccessNote(message: utility.wifiRuleAccessMessage) }
        }
        .padding(SettingsMetrics.s + 2)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(InsetPanel())
        .padding(.top, SettingsMetrics.xs)
    }

    private var needsWiFiName: Bool { triggerKind == "wifiJoin" || triggerKind == "wifiLeft" }

    /// The trigger kinds that name an app by bundle id.
    private static let appTriggerKinds: Set<String> = ["app", "appLaunch", "appQuit"]

    private var ruleDraftValid: Bool {
        if actionKind == "profile" && actionProfileSelection.resolve(in: utility.settings()).name == nil {
            return false
        }
        if Self.appTriggerKinds.contains(triggerKind)
            && triggerBundleID.trimmingCharacters(in: .whitespaces).isEmpty {
            return false
        }
        if triggerKind == "wifiJoin" && triggerSSID.trimmingCharacters(in: .whitespaces).isEmpty {
            return false
        }
        if actionKind == "reveal" && actionSeconds < 1 { return false }
        if actionKind == "awake"
            && !(1...MenuBarTriggerAction.holdAwakeMaxMinutes).contains(actionMinutes) { return false }
        if actionKind == "script" && actionScript.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return false
        }
        return true
    }

    private func addRule() {
        guard ruleDraftValid else { return }
        let trigger: MenuBarTrigger
        switch triggerKind {
        case "lock": trigger = .screenLocked
        case "app": trigger = .appActivated(
            bundleID: triggerBundleID.trimmingCharacters(in: .whitespaces))
        case "time": trigger = .timeOfDay(
            hour: min(23, max(0, triggerHour)),
            minute: min(59, max(0, triggerMinute)))
        case "acOn": trigger = .chargerConnected
        case "acOff": trigger = .chargerDisconnected
        case "battLow": trigger = .batteryBelow(percent: min(100, max(1, triggerPercent)))
        case "battHigh": trigger = .batteryAbove(percent: min(100, max(1, triggerPercent)))
        case "wifiJoin": trigger = .wifiJoined(
            ssid: triggerSSID.trimmingCharacters(in: .whitespaces))
        case "wifiAny": trigger = .wifiJoined(ssid: "")
        case "wifiLeft": trigger = .wifiLeft
        case "micOn": trigger = .microphoneInUse
        case "micOff": trigger = .microphoneIdle
        case "focusOn": trigger = .focusEnabled
        case "focusOff": trigger = .focusDisabled
        case "appLaunch": trigger = .appLaunched(
            bundleID: triggerBundleID.trimmingCharacters(in: .whitespaces))
        case "appQuit": trigger = .appQuit(
            bundleID: triggerBundleID.trimmingCharacters(in: .whitespaces))
        case "displayOn": trigger = .displayConnected
        case "displayOff": trigger = .displayDisconnected
        case "lidClosed": trigger = .lidClosed
        case "lidOpened": trigger = .lidOpened
        case "agentsWork": trigger = .agentsStartedWorking
        case "agentAsk": trigger = .agentNeedsYou
        case "agentsDone": trigger = .agentsFinished
        case "quotaLow": trigger = .quotaBelow(percent: min(100, max(1, triggerPercent)))
        case "sidePulseOn": trigger = .sidePulseConnected
        case "sidePulseOff": trigger = .sidePulseDisconnected
        default: trigger = .screenUnlocked
        }
        let action: MenuBarTriggerAction
        switch actionKind {
        case "profile":
            guard let name = actionProfileSelection.resolve(in: utility.settings()).name else { return }
            action = .applyProfile(name: name)
        case "showAll": action = .showAll
        case "reveal": action = .reveal(seconds: actionSeconds)
        case "script": action = .runScript(
            command: actionScript.trimmingCharacters(in: .whitespacesAndNewlines))
        case "awake": action = .holdAwake(seconds: MenuBarTriggerAction.awakeSeconds(minutes: actionMinutes))
        case "awakeHold": action = .holdAwake(seconds: nil)
        case "awakeOff": action = .releaseAwake
        default: action = .hideAll
        }
        utility.addTriggerRule(trigger: trigger, action: action)
        // Focus rules read through INFocusStatusCenter — the add is the
        // explicit user action the consent prompt is allowed to ride.
        if trigger == .focusEnabled || trigger == .focusDisabled {
            MenuBarSystemTriggerSource.requestFocusAuthorization { _ in }
        }
    }

    // MARK: Order

    /// The order is the hand's: a ⌘-drag, as macOS has always allowed.
    @ViewBuilder
    private var orderNote: some View {
        SettingsInformationRow(title: "Order", subtitle: "⌘-drag items to order them.")
    }
}

struct MenuBarWiFiRuleAccessNote: View {
    let message: String?

    var body: some View {
        Text(message ??
             "Location lets this rule read Wi-Fi names, and rules for any Wi-Fi change work without it.")
            .foregroundStyle(JRBarTokens.Ink.secondary)
            .jrbarType(.caption)
    }
}

/// The lead word of a rule-builder line — "When", "Then", "While",
/// "Hold" — so the pickers after it read as a sentence.
private struct RuleWord: View {
    let word: String

    init(_ word: String) { self.word = word }

    var body: some View {
        Text(word)
            .font(.subheadline.weight(.semibold))
            .foregroundStyle(JRBarTokens.Ink.secondary)
            .frame(minWidth: 40, alignment: .leading)
    }
}

struct MenuBarHoverTimingControls: View {
    let utility: MenuBarUtility

    var body: some View {
        VStack(alignment: .leading, spacing: SettingsMetrics.rowPadding) {
            SettingsControlLayout() {
                SettingLabel(title: "Show after hovering",
                             subtitle: "How long the pointer rests before hidden items appear.")
                    .frame(maxWidth: .infinity, alignment: .leading)
                HStack(spacing: 10) {
                    Slider(value: utility.bind(\.hoverRevealSeconds), in: MenuBarSettings.hoverRevealRange)
                        .frame(width: 160)
                        .accessibilityLabel("Show after hovering")
                    ValueText(text: "\(Int(clampingFinite: (utility.settings().hoverRevealSeconds * 1000).rounded()) ?? 0) ms")
                        .frame(width: 60, alignment: .trailing)
                }
            }
            if utility.settings().rehideMode == .timed {
                SettingsControlLayout() {
                    SettingLabel(title: "Hide after leaving",
                                 subtitle: "How quickly hover reveals hide after you leave the bar.")
                        .frame(maxWidth: .infinity, alignment: .leading)
                    HStack(spacing: 10) {
                        Slider(value: utility.bind(\.hoverHideSeconds), in: MenuBarSettings.hoverHideRange)
                            .frame(width: 160)
                            .accessibilityLabel("Hide after leaving")
                        ValueText(text: "\(Int(clampingFinite: (utility.settings().hoverHideSeconds * 1000).rounded()) ?? 0) ms")
                            .frame(width: 60, alignment: .trailing)
                    }
                }
            }
        }
    }
}
