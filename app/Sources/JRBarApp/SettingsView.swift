import JRBarUI
import JRBarCore
import SwiftUI

/// The Settings window's content: a System Settings-style sidebar and a
/// grouped form per page. Every control reads the daemon's document through
/// `SettingsStore` and writes through `set_setting`.
struct SettingsRootView: View {
    @Bindable var store: SettingsStore
    @FocusState private var searchFocused: Bool
    /// A hold from whatever hosts the window's content, kept.
    @Environment(\.ledPreviewsHeld) private var heldAbove

    var body: some View {
        NavigationSplitView {
            VStack(spacing: 0) {
                TextField("Search settings", text: $store.searchQuery)
                    .textFieldStyle(.roundedBorder)
                    .focused($searchFocused)
                    .onKeyPress(.downArrow) { store.moveSelectedHit(1); return .handled }
                    .onKeyPress(.upArrow) { store.moveSelectedHit(-1); return .handled }
                    .onSubmit { store.openSelectedHit() }
                    .accessibilityLabel("Search settings")
                    .padding(JRBarTokens.Space.md)
                SettingsSidebarList(store: store)
                Button { store.showAdvanced() } label: {
                    HStack(spacing: JRBarTokens.Space.sm) {
                        SidebarIcon(symbol: "slider.horizontal.3", tint: SettingsStore.Page.advanced.tint)
                        Text("Advanced…")
                        Spacer()
                    }
                    .padding(JRBarTokens.Space.md)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
            .navigationSplitViewColumnWidth(min: 190, ideal: 210, max: 250)
            // ⌘F lands in the search field from anywhere in the window.
            .background {
                Button("Search \(SurfaceWords.settings)") { searchFocused = true }
                    .keyboardShortcut("f", modifiers: .command)
                    .hidden()
                    .accessibilityHidden(true)
            }
        } detail: {
            // No NavigationStack: no page pushes a destination, and the
            // stack measured the whole form once more on every pass.
            SettingsPageContainer(store: store, page: store.page.visiblePage)
        }
        .navigationSplitViewStyle(.balanced)
        .task { store.t3Integration.refresh(core: store.core) }
        .onChange(of: store.isLive) { _, live in
            if live { store.t3Integration.refresh(core: store.core) }
        }
        .frame(minWidth: 640, minHeight: 420)
        // A covered, minimised or far-Space window holds every preview.
        .environment(\.ledPreviewsHeld, heldAbove || store.windowCovered)
        .sheet(item: WindowPresenter.presentation(Binding(get: { store.sheet }, set: {
            if let sheet = $0 { store.sheet = sheet } else { store.closeSettingsSheet() }
        }))) { destination in
            SettingsSheetContent(store: store, sheet: destination)
                .background(NonblockingSheetWindow().frame(width: 0, height: 0).allowsHitTesting(false))
        }
        .settingsChildSheets(store: store, active: store.sheet == nil)
        .confirmationDialog(
            "Remove the hook for \(store.pendingIntegrationRemoval.map(ProviderPalette.displayName(for:)) ?? "")?",
            isPresented: WindowPresenter.presentation(Binding(
                get: { store.pendingIntegrationRemoval != nil },
                set: { if !$0 { store.cancelIntegrationRemoval() } })),
            titleVisibility: .visible
        ) {
            Button("Remove Hook", role: .destructive) { store.confirmIntegrationRemoval() }
            Button("Cancel", role: .cancel) { store.cancelIntegrationRemoval() }
        } message: {
            Text("Removes JR-Bar's hooks from this provider's configuration. You can install them again in Agents.")
        }

    }
}

struct SettingsSidebarList: View {
    @Bindable var store: SettingsStore

    var body: some View {
        ScrollViewReader { proxy in
            List(selection: Binding(get: { store.page.visiblePage }, set: { page in
                store.open(named: page.rawValue)
            })) {
                if store.searchQuery.trimmingCharacters(in: .whitespaces).isEmpty {
                    ForEach(SettingsStore.Page.sidebarPages) { page in
                        sidebarRow(page)
                    }
                } else { SettingsSearchResults(store: store) }
            }
            .listStyle(.sidebar)
            .onChange(of: store.selectedHit?.id) { _, id in
                if let id { proxy.scrollTo(id) }
            }
        }
    }

    private func sidebarRow(_ page: SettingsStore.Page) -> some View {
        Label {
            Text(page.title)
                .foregroundStyle(store.page.visiblePage == page ? JRBarTokens.Ink.onAccent : JRBarTokens.Ink.label)
        } icon: {
            SidebarIcon(symbol: page.symbol, tint: page.tint)
        }
        .jrbarSidebarSelection(store.page.visiblePage == page)
        .listRowInsets(EdgeInsets())
        .tag(page)
    }
}

/// The sidebar while searching: the best-matching rows, each naming the
/// page or feature it lives in. The marked one's page shows beside the
/// list; a click or Return opens the row itself.
struct SettingsSearchResults: View {
    @Bindable var store: SettingsStore

    var body: some View {
        let results = store.searchHits
        if results.isEmpty {
            Text("No settings match.")
                .foregroundStyle(JRBarTokens.Ink.secondary)
        } else {
            ForEach(results) { entry in
                // A row inside a card wears that card's own tile.
                let toy = entry.card.flatMap(store.cardToy)
                let selected = store.selectedHit?.id == entry.id
                let ink = selected ? JRBarTokens.Ink.onAccent : JRBarTokens.Ink.secondary
                Button {
                    store.reveal(entry)
                } label: {
                    HStack(spacing: 8) {
                        SidebarIcon(symbol: toy?.symbol ?? entry.chapter.symbol,
                                    tint: toy.map { ToyCard.tint(for: $0.id, page: entry.chapter.tint) } ?? entry.chapter.tint)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(entry.title)
                                .lineLimit(1)
                            Text(entry.deviceID.flatMap { id in store.deviceEntries.first { $0.id == id }?.name } ?? entry.destination)
                                .foregroundStyle(ink)
                                .jrbarType(.caption)
                                .lineLimit(1)
                        }
                    }
                    .jrbarSidebarSelection(selected)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .listRowInsets(EdgeInsets())
                .accessibilityHint("Opens \(entry.destination)")
                .accessibilityAddTraits(selected ? .isSelected : [])
            }
        }
    }
}

/// System Settings tints each sidebar glyph inside a small rounded square.
struct SidebarIcon: View {
    let symbol: String
    let tint: Color

    var body: some View {
        SettingsIconTile(symbol: symbol, tint: tint, size: SettingsMetrics.sidebarTile)
    }
}

extension SettingsStore {
    /// The toy or utility a search hit's card id names, so the hit can
    /// wear that card's tile.
    func cardToy(_ id: String) -> (any Toy)? {
        if id == "keepAwake" { return KeepAwakeUtility.shared }
        var cards: [any Toy] = []
        if let utilities {
            cards += [utilities.menuBar, utilities.dock, utilities.agents] as [any Toy]
        }
        if let toys {
            if let notch = toys.notch { cards.append(notch) }
            cards += toys.toys
        }
        return cards.first { $0.id == id }
    }
}

extension SettingsStore.Page {
    static let sidebarPages: [Self] = [.general, .agents, .alerts, .devices, .notch, .toys]

    var visiblePage: Self {
        if self == .utilities { return .notch }
        return Self.sidebarPages.contains(self) ? self : .general
    }
}

/// One page: the form, an offline banner when the daemon has not sent its
/// document, and a transient error line for refused writes.
struct SettingsPageContainer: View {
    @Bindable var store: SettingsStore
    let page: SettingsStore.Page
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var featureHasHeading: Bool {
        guard let id = store.subpage else { return false }
        return store.cardToy(id) != nil
    }

    var body: some View {
        // The store rides the environment so a toy or utility card can
        // read its own disclosure and light from it; a search hit into a
        // card scrolls the page to that card.
        ScrollViewReader { proxy in
            form
                .task(id: store.revealRequest) { await scrollToHit(proxy) }
        }
        .environment(store)
        .id("\(page.rawValue)/\(store.subpage ?? "")/\(store.selectedProvider ?? "")")
    }

    /// Scroll to what a search hit or a link opened, once the new page has
    /// laid its rows out: its card (lit for a beat, unless a newer hit
    /// took it) or, for a row on a daemon page, the group it sits in; for
    /// a chapter, the place that chapter starts.
    private func scrollToHit(_ proxy: ScrollViewProxy) async {
        if let chapter = store.pendingChapter, chapter.page == page {
            store.pendingChapter = nil
            if let anchor = chapter.anchor {
                try? await Task.sleep(for: .milliseconds(120))
                guard !Task.isCancelled else { return }
                withAnimation(reduceMotion ? nil : JRBarTokens.Motion.rowChange.animation(reduceMotion: reduceMotion)) {
                    proxy.scrollTo(anchor, anchor: .top)
                }
            }
            return
        }
        guard let hit = store.searchHit, hit.page == page else { return }
        let card = store.highlightedCard
        guard store.sheet == nil else { return }
        let target = card.map(SettingsStore.cardAnchor)
            ?? (hit.group.isEmpty ? hit.chapter.anchor : SettingsStore.groupAnchor(hit.group))
        try? await Task.sleep(for: .milliseconds(120))
        guard !Task.isCancelled else { return }
        withAnimation(reduceMotion ? nil : JRBarTokens.Motion.rowChange.animation(reduceMotion: reduceMotion)) {
            if let target { proxy.scrollTo(target, anchor: .top) }
            proxy.scrollTo(hit.rowAnchor, anchor: .top)
        }
        guard let card else { return }
        try? await Task.sleep(for: .seconds(2.4))
        guard !Task.isCancelled, store.highlightedCard == card else { return }
        store.highlightedCard = nil
    }

    private var form: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
            if store.sheet == nil && (!store.isLive || !store.hasDocument) {
                SettingsConnectionBanner(store: store)
            }
            if !featureHasHeading {
                SettingsPageHeader(page: page)
            }
            if let seal = store.seal {
                let showsResult = seal.result?.place != .providerUsage || store.selectedProvider == nil
                if seal.notice != nil || (showsResult && seal.result != nil) {
                    Section {
                        SettingsSealBanner(seal: seal, showsResult: showsResult)
                    }
                }
            }
            if !featureHasHeading { SettingsPageNotice(store: store, page: page) }
            if let provider = store.selectedProvider {
                SettingsProviderDetail(store: store, provider: provider)
            } else if let subpage = store.subpage, subpage != "advanced", let toy = store.cardToy(subpage) {
                SettingsBackRow(store: store)
                SettingsFeatureDetail(toy: toy)
            } else {
                SettingsPageBody(store: store, page: page)
            }
            }
            .padding(JRBarTokens.Space.xl)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .background(JRBarTokens.Ink.content)
        .disclosureGroupStyle(SettingsDisclosureStyle())
        .toggleStyle(CardToggleStyle())
        .controlSize(.small)
        .animation(JRBarTokens.Motion.rowChange.animation(reduceMotion: reduceMotion), value: store.lastError == nil)
        .animation(JRBarTokens.Motion.rowChange.animation(reduceMotion: reduceMotion), value: store.status == nil)
    }
}

// MARK: - Atoms

extension SettingsStore.Chapter {
    /// Where the chapter starts on its page: the anchor of its first
    /// titled group. nil for a chapter at the top of its page.
    var anchor: String? {
        switch self {
        case .usage: return SettingsStore.groupAnchor("Usage")
        case .sounds: return SettingsStore.groupAnchor("Event sounds")
        case .lighting: return SettingsStore.groupAnchor("Provider colours")
        case .toys: return SettingsStore.groupAnchor(SurfaceWords.toys)
        case .advanced: return SettingsStore.groupAnchor("Advanced")
        default: return nil
        }
    }
}

/// What a page is made of: its chapters in order, each the view that
/// used to be a page of its own.
struct SettingsPageBody: View {
    @Bindable var store: SettingsStore
    let page: SettingsStore.Page

    var body: some View {
        switch page {
        case .general: GeneralPage(store: store)
        case .agents: SettingsAgentsPage(store: store)
        case .alerts: NotificationsPage(store: store)
        case .devices: DevicesPage(store: store)
        case .notch, .utilities: SettingsNotchToolsPage(store: store)
        case .toys: ToysPage(store: store)
        case .shortcuts, .remote, .privacy, .integrations, .advanced: GeneralPage(store: store)
        }
    }
}

extension View {
    func settingsChildSheets(store: SettingsStore, active: Bool = true) -> some View {
        self
        .sheet(isPresented: WindowPresenter.presentation(Binding(get: { active && store.calibrating != nil }, set: { if !$0 { store.calibrating = nil } }))) {
            CalibrationSheet(store: store, deviceID: store.calibrating ?? "", dismiss: { store.calibrating = nil })
        }
        .sheet(isPresented: WindowPresenter.presentation(Binding(get: { active && store.firmware.sheetDeviceID != nil }, set: { if !$0 { store.firmware.closeSheet() } }))) {
            FirmwareSheet(store: store)
        }
        .sheet(isPresented: WindowPresenter.presentation(Binding(get: { active && store.doctorReport != nil }, set: { if !$0 { store.doctorReport = nil } }))) {
            DoctorSheet(report: store.doctorReport ?? .object([:]), dismiss: { store.doctorReport = nil })
        }
        .confirmationDialog(
            "Reset \(store.resetTarget?.title ?? "") to defaults?",
            isPresented: WindowPresenter.presentation(Binding(get: { active && store.resetTarget != nil }, set: { if !$0 { store.resetTarget = nil } })),
            titleVisibility: .visible
        ) {
            Button("Reset", role: .destructive) {
                if let page = store.resetTarget { store.resetPage(page) }
                store.resetTarget = nil
            }
            Button("Cancel", role: .cancel) { store.resetTarget = nil }
        } message: {
            Text(store.resetTarget.map(SettingsStore.resetMessage(for:)) ?? "")
        }
    }
}
