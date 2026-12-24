import Foundation
import SwiftUI
import JRBarCore
import JRBarUI
import Testing
@testable import JRBarApp

/// Settings search: the ranking lands a row's own words on its row, a
/// page's synonyms on the page, and the listed rows can never name a
/// title the app no longer draws.
@Suite struct SettingsSearchTests {
    private var entries: [SettingsSearchEntry] {
        SettingsSearch.rows + SettingsSearch.pages + SettingsSearch.shortcutRows
    }

    @Test func sharedFieldsHaveUniqueCatalogueKeysAndSearchEntries() throws {
        let fields = SettingsFormRows.fields
        let knownKeys = Set(SettingsKey.all.map(\.path))
        let rowsByTitle = Dictionary(grouping: SettingsSearch.rows, by: \.title)
        let paths = Set(fields.map(\.path))
        #expect(paths.count == fields.count)
        #expect(paths.isSubset(of: knownKeys))
        for field in fields {
            let expected = try #require(SettingsCatalogueHomes.expected[field.path])
            let matches = try #require(rowsByTitle[field.title], "\(field.path) has no search result")
            #expect(matches.contains { entry in
                if expected.hasPrefix("studio.") { return entry.chapter == .lighting }
                if let group = entry.advancedGroup { return expected == "sheet.\(group)" }
                if expected == "devices/hardware" {
                    return entry.chapter == .devices && ["Devices", "Pro & Dot", "Firmware"].contains(entry.group)
                }
                return entry.page.rawValue == expected
            }, "\(field.path) searches outside \(expected)")
        }
    }

    @Test @MainActor func permissionSearchOpensTheFeatureThatAsks() throws {
        let store = SettingsStore(core: CoreModel(socketPath: "/nonexistent-settings-permission.sock"))
        let cases: [(String, SettingsSearchEntry, SettingsStore.Page, SettingsSheet?)] = [
            ("Focus Status", SettingsFormRows.followFocus.search, .alerts, nil),
            ("Named Focus rules", SettingsFormRows.namedFocusRules.search, .alerts, .advanced),
            ("Full Disk Access", SettingsFormRows.namedFocusAccess, .alerts, .advanced),
            ("Notifications", SettingsFormRows.notificationAccess, .alerts, .advanced),
            ("Bluetooth device notices", SettingsFormRows.bluetoothDeviceNotices, .notch, .feature("notch")),
            ("Manage Dock access", SettingsFormRows.dockAccessibility, .notch, .feature("dock")),
            ("Allow Screen Recording", SettingsFormRows.dockScreenRecording, .notch, .feature("dock")),
        ]
        for (query, row, page, sheet) in cases {
            let matches = SettingsSearch.search(query, in: store.searchEntries)
            let hit = try #require(matches.first { $0.id == row.id }, "\(query) must find its permission row")
            store.reveal(hit)
            #expect(store.page == page)
            #expect(store.sheet == sheet)
        }
        #expect(store.pendingWrites == 0)
        #expect(store.values.bool(SettingsPath(SettingsFormRows.namedFocusRules.path)) != true)
    }

    @Test func aRowsOwnWordsLandOnTheRow() {
        let lid = SettingsSearch.search("lid closed", in: entries).first
        #expect(lid?.title == "With the lid closed")
        #expect(lid?.page == .general)
        #expect(lid?.chapter == .general)
        #expect(SettingsSearch.search("alert burst", in: entries).first?.title == "Alert burst")
        #expect(SettingsSearch.search("launch at login", in: entries).first?.chapter == .general)
    }

    @Test func postQuantumSSHIsAnOptionalRemoteSetting() throws {
        let row = SettingsFormRows.requirePostQuantumSSH
        let path = SettingsPath(row.path)
        let older = SettingsDocument(.object(["remote_peers": .object(["enabled": .bool(true)])]))
        #expect(older.bool(path) == nil)
        #expect(older.replacing(path, with: .bool(true)).bool(path) == true)
        #expect(older.replacing(path, with: .string("true")).bool(path) == nil)
        let hit = try #require(SettingsSearch.search("post-quantum SSH", in: entries).first)
        #expect(hit == row.search)
        #expect(hit.advancedGroup == .remote)
    }

    @Test @MainActor func usageCenterSearchRevealsItsEntry() throws {
        let entry = try #require(SettingsSearch.search("usage center", in: entries).first)
        #expect(entry.title == "Usage Center")
        #expect(entry.group == "Usage")
        #expect(entry.chapter == .usage)
        let settings = SettingsStore(core: CoreModel())
        settings.reveal(entry)
        #expect(settings.page == entry.page)
        #expect(settings.searchHit == entry)
    }

    @Test func aPartialWordStillFindsIt() {
        #expect(SettingsSearch.search("webho", in: entries).first?.title == "Webhook URL")
        #expect(SettingsSearch.search("calib", in: entries).contains { $0.title == "Colour calibration" })
    }

    @Test func aPagesSynonymsLandOnThePage() {
        #expect(SettingsSearch.search("sound", in: entries).first?.chapter == .sounds)
        #expect(SettingsSearch.search("dnd", in: entries).contains { $0.chapter == .notifications && $0.title == SettingsStore.Chapter.notifications.title })
        #expect(SettingsSearch.search("hotkey", in: entries).contains { $0.chapter == .shortcuts })
    }

    @Test func quickTogglesAreFoundByTheirChipWords() {
        let hits = SettingsSearch.search("microphone", in: entries)
        // The Sounds page's microphone row answers the same word; the chip is found too.
        let chip = hits.first { $0.title == SystemToggle.micMute.longTitle }
        #expect(chip?.chapter == .shortcuts)
        #expect(hits.prefix(3).contains { $0.title == SystemToggle.micMute.longTitle })
    }

    @Test func theCommandLineToolIsFoundByTerminalWords() {
        #expect(SettingsSearch.search("cli", in: entries).contains { $0.title == "jrbar in Terminal" })
        #expect(SettingsSearch.search("command line", in: entries).first?.title == "jrbar in Terminal")
        #expect(SettingsSearch.search("terminal", in: entries).first?.chapter == .shortcuts)
    }

    @Test func accentsCaseAndPunctuationDoNotMatter() {
        #expect(SettingsSearch.search("COLOUR-calibration", in: entries).first?.title == "Colour calibration")
        #expect(SettingsSearch.search("  ", in: entries).isEmpty)
        #expect(SettingsSearch.search("zzqqxx", in: entries).isEmpty)
    }

    @Test @MainActor func everyCatalogueKeyHasItsRenderedDestination() async throws {
        try await SettingsRenderProofTests.assertCatalogueHomes()
    }

    @Test @MainActor func renderedSettingsAndCardsHaveControlsOrInformation() async throws {
        let broken = SettingsGroup {
            SettingLabel(title: "Detached label")
            SettingsRow("Missing control") { EmptyView() }
            SettingsNavigationRow("Open details") {}
            SettingsInformationRow(title: "Current status")
            LabeledContent { EmptyView() } label: { SettingLabel(title: "Empty labeled row") }
        }
        .cardBodyStyle()
        let report = await rowIssues(in: broken)
        #expect(report == ["Detached label", "Missing control", "Labeled row without a control"])

        let fixture = try SettingsRenderProofTests.fixture()
        defer { fixture.toys.shutdown() }
        let store = fixture.settings
        for page in SettingsStore.Page.sidebarPages {
            store.page = page
            let body = SettingsPageBody(store: store, page: page).environment(store)
            let issues = await rowIssues(in: body)
            #expect(issues.isEmpty, "\(page.title): \(issues)")
        }
        store.showAdvanced()
        store.advancedGroups = Set(SettingsAdvancedGroup.allCases)
        let advanced = SettingsSheetContent(store: store, sheet: .advanced)
        let advancedIssues = await rowIssues(in: advanced)
        #expect(advancedIssues.isEmpty, "Advanced: \(advancedIssues)")

        for id in UtilitySettingsRenderProofTests.cards + ["seasonal"] {
            let content: AnyView
            if id == "seasonal" {
                content = AnyView(SeasonalSettingsSection(toys: fixture.toys).cardBodyStyle())
            } else {
                let toy = try #require(store.cardToy(id))
                content = AnyView(SettingsFeatureDetail(toy: toy))
            }
            let card = content.environment(store)
            for open in [false, true] {
                store.setFold(SettingsFeatureOptions.fold(id), open: open)
                for section in SettingsFeatureOptions.sectionTitles[id] ?? [] {
                    store.setFold(SettingsFeatureOptions.section(id, section), open: open)
                }
                let issues = await rowIssues(in: card)
                #expect(issues.isEmpty, "\(id), more options open: \(open), \(issues)")
            }
        }
    }

    @MainActor private func rowIssues<V: View>(in view: V) async -> Set<String> {
        let audited = view.environment(\.auditSettingsRows, true)
        return await SettingsRenderProofTests.settingsPreference(SettingsRowsMissingControls.self, in: audited)
    }

    @Test @MainActor func moreOptionsSearchMountsItsTargetWithoutEditingSettings() async throws {
        let fixture = try SettingsRenderProofTests.fixture()
        defer { fixture.toys.shutdown() }
        let awake = KeepAwakeUtility.shared
        let previousHolders = awake.proofHolders
        awake.proofHolders = []
        defer { awake.proofHolders = previousHolders }
        let store = fixture.settings
        let cases: [(String, String)] = [
            ("menuBar", SettingsWords.hiddenItemBackground), ("dock", "Open previews on"), ("notch", "Display"),
            ("keepAwake", "Heads-up before it ends"), ("agents", "Quiet while you watch"),
            ("confetti", "Hang time"), ("aquarium", "Bubbles"), ("notch-buddy", "Take walks"),
            ("fold", "Perspective"), ("seasonal", SeasonalHoliday.christmas.displayName),
        ]
        let coreDocument = fixture.core.settings?.document
        let utilities = fixture.utilities.state
        let toys = fixture.toys.state
        for (id, title) in cases {
            let card: AnyView
            if id == "seasonal" {
                card = AnyView(SeasonalSettingsSection(toys: fixture.toys).cardBodyStyle())
            } else {
                card = AnyView(SettingsFeatureDetail(toy: try #require(store.cardToy(id))))
            }
            let view = card.environment(store)
            let fold = SettingsFeatureOptions.fold(id)
            store.setFold(fold, open: false)
            let folded = await SettingsRenderProofTests.settingsPreference(SettingsFeatureRowTitles.self, in: view)
            #expect(!folded.contains(title), "\(id) should start folded")

            let hit = store.searchEntries.first { $0.card == id && $0.title == title }
            if id == "fold" && !LidAngleSensor.isPresent {
                #expect(hit == nil, "Fold is omitted on a Mac without a sensor")
                store.setFold(fold, open: true)
            } else {
                let entry = try #require(hit)
                store.reveal(entry)
                #expect(store.isFoldOpen(fold))
                #expect(store.searchHit == entry)
            }

            let opened = await SettingsRenderProofTests.settingsPreference(SettingsFeatureRowTitles.self, in: view)
            #expect(opened.contains(title), "\(id) did not mount \(title)")
            print("Feature labels \(id): \(folded.count) closed, \(opened.count) open")
        }
        #expect(fixture.core.settings?.document == coreDocument)
        #expect(fixture.utilities.state == utilities)
        #expect(fixture.toys.state == toys)
    }

    @Test func everyConditionalHintNamesARowTheListHas() {
        for key in SettingsSearch.hints.keys {
            let parts = key.split(separator: "/", maxSplits: 2).map(String.init)
            #expect(parts.count == 3)
            #expect(SettingsSearch.rows.contains { $0.chapter.rawValue == parts[0] && $0.group == parts[1] && $0.title == parts[2] },
                    "\(key) hints at a row the search does not list")
        }
        for entry in SettingsSearch.rows where SettingsSearch.hints["\(entry.chapter.rawValue)/\(entry.group)/\(entry.title)"] != nil {
            #expect(entry.hint != nil, "\(entry.title) lost its hint")
        }
    }

    @Test func everyToyCatalogTitleIsStillARowItsCardDraws() {
        // The card rows are hand-kept too: each title must still be the
        // exact `SettingLabel` title that card's own controls draw, and
        // each key must still be the id its card declares. Reading only
        // the card's own files keeps a same-named row on another card
        // ("Render with", "Density") from vouching for this one.
        let sources = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appending(path: "Sources/JRBarApp")
        let homes: [String: [String]] = [
            "notch": ["Toys/NotchToy.swift", "Toys/NotchControlsView.swift"],
            "notch-buddy": ["Toys/NotchBuddyToy.swift"],
            "confetti": ["Toys/ConfettiToy.swift", "Toys/ConfettiCard.swift"],
            "aquarium": ["Toys/Aquarium"],
            "fold": ["Toys/Fold"],
            "menuBar": ["Utilities/MenuBar"],
            "dock": ["Utilities/Dock"],
            "agents": ["Utilities/Agents"],
        ]
        func text(of home: String) -> String {
            let url = sources.appending(path: home)
            guard url.pathExtension != "swift" else {
                return (try? String(contentsOf: url, encoding: .utf8)) ?? ""
            }
            var joined = ""
            let walker = FileManager.default.enumerator(at: url, includingPropertiesForKeys: nil)
            while let file = walker?.nextObject() as? URL {
                guard file.pathExtension == "swift" else { continue }
                joined += (try? String(contentsOf: file, encoding: .utf8)) ?? ""
            }
            return joined
        }
        #expect(Set(homes.keys) == Set(ToySearchCatalog.rows.keys), "every listed card says where it lives")
        for (card, rows) in ToySearchCatalog.rows {
            let cardText = (homes[card] ?? []).map(text(of:)).joined()
            #expect(!cardText.isEmpty, "\(card)'s files are gone")
            #expect(!rows.isEmpty, "\(card) lists no rows")
            #expect(cardText.contains("let id = \"\(card)\"")
                    || cardText.contains("var id: String { \"\(card)\" }"),
                    "no card declares the id \(card)")
            let sharedTitles = [
                SettingsWords.hideItemsInPlace: "SettingsWords.hideItemsInPlace",
                SettingsWords.hideWithSwitches: "SettingsWords.hideWithSwitches",
                SettingsWords.hiddenItemBackground: "SettingsWords.hiddenItemBackground",
                SettingsWords.reopenMenuBarApps: "SettingsWords.reopenMenuBarApps",
                SettingsWords.hiddenItemsListPosition: "SettingsWords.hiddenItemsListPosition",
                SurfaceWords.hiddenItemsList: "SurfaceWords.hiddenItemsList",
                SurfaceWords.palette: "SurfaceWords.palette",
            ]
            for row in rows {
                let title = sharedTitles[row.title] ?? "\"\(row.title)\""
                let label = ["SettingLabel(title: ", "SettingsInformationRow(title: ", "SettingsNavigationRow("]
                #expect(label.contains { cardText.contains($0 + title) }, "\(card) no longer draws \(row.title)")
            }
            #expect(Set(rows.map(\.title)).count == rows.count, "\(card) lists a row twice")
        }
    }

    @Test func aConditionalRowNamesTheSwitchThatShowsIt() {
        // A card draws some rows only while another is on. Searching for
        // one must say so, and the switch it names must be a row of the
        // same card, or the hint would send a person nowhere.
        var conditional = 0
        for (card, rows) in ToySearchCatalog.rows {
            let titles = Set(rows.map(\.title))
            for row in rows {
                guard let needs = row.needs else { continue }
                conditional += 1
                #expect(titles.contains(needs), "\(card): \(row.title) needs \(needs), which is not a row")
                #expect(row.hint?.contains(needs) == true)
            }
        }
        #expect(conditional >= 14, "the notch's and the confetti card's conditional rows are marked")
        #expect(ToySearchRow("Capsule tick").hint == nil, "an always-drawn row carries no hint")
    }

    @Test @MainActor func aConditionalRowResultCarriesItsHint() {
        let core = CoreModel()
        let settings = SettingsStore(core: core)
        let toys = ToysStore(core: core, settings: settings, state: ToysState(),
                             cardModel: makeTestCardModel(), notchRuntimeEnabled: false)
        settings.toys = toys
        let held = settings.searchEntries.first { $0.title == "A held burst" }
        #expect(held?.card == "confetti")
        #expect(held?.subtitle?.contains("Quiet the toys") == true)
    }

    @Test @MainActor func aRowInsideACardLandsOnThatCard() {
        let core = CoreModel()
        let settings = SettingsStore(core: core)
        let toys = ToysStore(core: core, settings: settings, state: ToysState(),
                             cardModel: makeTestCardModel(), notchRuntimeEnabled: false)
        settings.toys = toys
        let searchable = settings.searchEntries
        let lyrics = SettingsSearch.search("synced lyrics", in: searchable).first
        #expect(lyrics?.title == "Synced lyrics")
        #expect(lyrics?.chapter == .notch)
        #expect(lyrics?.page == .notch)
        #expect(lyrics?.card == "notch")
        #expect(SettingsSearch.search("lrclib", in: searchable).first?.card == "notch")
        let screensaver = SettingsSearch.search("screensaver", in: searchable).first
        #expect(screensaver?.card == "aquarium")
        #expect(screensaver?.chapter == .toys)
        #expect(screensaver?.page == .toys)
        #expect(searchable.contains { $0.title == "Notch" && $0.chapter == .notch && $0.card == "notch" })
        withExtendedLifetime(toys) {}
    }

    @Test @MainActor func resultsCanBeToldApartAndComeInAUsefulOrder() throws {
        let fixture = try SettingsRenderProofTests.fixture()
        defer { fixture.toys.shutdown() }
        let entries = fixture.settings.searchEntries
        let sound = SettingsSearch.search("sound", in: entries)
        #expect(sound.first?.title == "Sounds")
        #expect(sound.first?.page == .alerts)
        let toys = sound.filter { $0.title == "Sound" }.map(\.destination)
        #expect(Set(toys) == ["Aquarium › Sound", "Confetti › Sound"])
        let firstToy = try #require(sound.firstIndex { $0.title == "Sound" })
        let lastSetting = try #require(sound.lastIndex { $0.chapter == .sounds })
        #expect(lastSetting < firstToy)
        let icons = try #require(SettingsSearch.search("hide icons", in: entries).first)
        #expect(icons.title == "Hide menu bar items")
        #expect(icons.destination == "Notch & Tools")
        for query in ["aquarium", "confetti", "keep awake"] {
            let hit = try #require(SettingsSearch.search(query, in: entries).first)
            #expect(hit.namesPlace && hit.title.lowercased() == query)
        }
        for word in ["sound", "display", "size", "speed", "notch", "brightness", "pin to"] {
            let lines = SettingsSearch.search(word, in: entries).map { "\($0.title), \($0.destination), \($0.deviceID ?? "")" }
            #expect(Set(lines).count == lines.count, "\(word) lists two rows that read the same")
        }
    }

    @Test @MainActor func typingShowsThePageAndTheKeysChooseAHit() throws {
        let fixture = try SettingsRenderProofTests.fixture()
        defer { fixture.toys.shutdown() }
        let store = fixture.settings
        store.page = .general
        store.searchQuery = "sound"
        #expect(store.selectedHit == store.searchHits.first)
        #expect(store.page == .alerts)
        #expect(store.searchHit == nil && store.sheet == nil, "looking opens nothing")
        store.moveSelectedHit(-1)
        #expect(store.selectedHit == store.searchHits.first)
        store.moveSelectedHit(1)
        #expect(store.selectedHit == store.searchHits[1])
        store.searchQuery = "aquarium sound"
        store.settleSearch()
        #expect(store.page == .toys)
        #expect(store.sheet == nil)
        store.openSelectedHit()
        #expect(store.searchHit?.destination == "Aquarium › Sound")
        #expect(store.sheet == .feature("aquarium"))
        store.searchQuery = ""
        #expect(store.selectedHit == nil)
        #expect(store.pendingWrites == 0)
    }

    @Test @MainActor func revealingACardRowOpensAndLightsTheCard() {
        let settings = SettingsStore(core: CoreModel())
        let hit = SettingsSearchEntry(.notch, "Notch", "Synced lyrics", card: "notch")
        let before = settings.revealRequest
        settings.reveal(hit)
        #expect(settings.page == .notch)
        #expect(settings.searchHit == hit)
        #expect(settings.expandedCards.contains("notch"))
        #expect(settings.highlightedCard == "notch")
        #expect(settings.revealRequest == before + 1)
        // The same hit again still asks the page to scroll.
        settings.reveal(hit)
        #expect(settings.revealRequest == before + 2)
        // Folding the card by hand is the person's.
        settings.setCard("notch", expanded: false)
        #expect(!settings.expandedCards.contains("notch"))
        // A daemon-page row names itself and lights no card; leaving
        // the page lets the light go.
        settings.reveal(hit)
        settings.page = .general
        #expect(settings.highlightedCard == nil)
        #expect(settings.searchHit == nil)
        settings.reveal(SettingsSearchEntry(.general, "Power", "Lid closed"))
        #expect(settings.highlightedCard == nil)
        #expect(settings.revealRequest == before + 4, "a row on a daemon page asks the page to scroll to its group too")
        #expect(SettingsStore.groupAnchor("Power") == "group:Power")
    }

    @Test func everyPageAndChapterIsSearchable() {
        // "Utilities" is a heading no page draws, so search must not offer it.
        let chapters = SettingsStore.Chapter.allCases.filter { $0 != .utilities }
        #expect(SettingsSearch.pages.map(\.chapter) == chapters)
        #expect(Set(SettingsSearch.pages.map(\.page)) == Set(SettingsStore.Page.sidebarPages))
        for chapter in chapters {
            #expect(SettingsSearch.pageKeywords[chapter] != nil, "\(chapter) has no search words")
        }
    }
}
