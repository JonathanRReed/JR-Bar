import JRBarTestSupport
import AppKit
import Foundation
import Testing
@testable import JRBarCore
@testable import JRBarApp

/// The Overview's selection model: presets, search, saved-filter
/// definitions, strip counts, and the keyboard walk — all over the
/// daemon's roster rows, none of it inventing a second projection.
@MainActor
@Suite(.temporaryDirectory) struct OverviewTests {

    private static func entry(
        _ id: String,
        provider: String = "codex",
        kind: String = "main",
        label: String? = nil,
        cwd: String? = nil,
        mode: String? = "working",
        lifecycle: String? = "active",
        remote: Bool = false,
        ask: CoreAsk? = nil,
        pinned: Bool = false,
        visibility: String? = "live",
        outcome: String? = "none",
        review: String? = "pending",
        freshness: String? = "live",
        tool: String? = nil,
        message: String? = nil,
        workers: Int = 0
    ) -> CoreRosterEntry {
        CoreRosterEntry(
            session: CoreSession(
                id: id, provider: provider, kind: kind, label: label, cwd: cwd,
                mode: mode, lifecycle: lifecycle, ask: ask, workers: workers,
                remote: remote, tool: tool, message: message
            ),
            schema: 1, pinned: pinned, visibility: visibility,
            axes: (outcome == nil && review == nil && freshness == nil) ? nil
                : CoreSessionAxes(outcome: outcome, review: review, freshness: freshness)
        )
    }

    private static func store(with rows: [CoreRosterEntry]) -> OverviewStore {
        let store = OverviewStore(core: CoreModel())
        store.roster = rows
        return store
    }

    // MARK: Presets

    @Test func needsMeKeepsAskedAndPinnedRows() {
        let asked = Self.entry("a", ask: CoreAsk(session: "a", kind: "question", summary: "?"))
        let pinnedDone = Self.entry("b", mode: "completed", lifecycle: "completed",
                                    pinned: true, visibility: "hidden",
                                    outcome: "succeeded", review: "unreviewed", freshness: "delayed")
        let quiet = Self.entry("c")
        let store = Self.store(with: [asked, pinnedDone, quiet])
        store.filter = OverviewFilter(preset: .needsMe)
        #expect(store.rows.map(\.id) == ["a", "b"])
    }

    @Test("an empty Needs me is nobody waiting, with the whole roster's working count one click away")
    func quietNeedsMe() {
        let store = Self.store(with: [
            Self.entry("w1", mode: "tool_running"),
            Self.entry("w2", mode: "working"),
            Self.entry("done", mode: "completed", lifecycle: "completed", outcome: "succeeded"),
        ])
        #expect(store.filter.preset == .needsMe, "Needs me stays the default view")
        #expect(store.rows.isEmpty)
        #expect(store.nobodyWaiting)
        #expect(store.workingOverall == 2)
        #expect(store.wholeRosterPhrase == "2 working overall · 3 outside this view")

        store.search = "w1"
        #expect(!store.nobodyWaiting, "a search that matches nothing is not the quiet state")
        store.search = ""

        store.showWorking()
        #expect(store.filter.preset == .working)
        #expect(Set(store.rows.map(\.id)) == ["w1", "w2"])
        #expect(!store.nobodyWaiting)
        #expect(store.wholeRosterPhrase == "2 working overall · 1 outside this view")

        store.filter = OverviewFilter(preset: .all)
        #expect(store.wholeRosterPhrase == nil, "every row shows: nothing to add")
        #expect(!Self.store(with: []).nobodyWaiting, "an empty roster is Nothing on record")
    }

    @Test("History's and the Overview's times follow the reader's 12- or 24-hour clock")
    func localeClocks() {
        let date = Date(timeIntervalSince1970: 1_788_982_900)
        let us = Locale(identifier: "en_US"), gb = Locale(identifier: "en_GB")
        for text in [HistoryStore.clock(date, locale: us), OverviewStore.clockTime(date, locale: us)] {
            #expect(text.hasSuffix("AM") || text.hasSuffix("PM"), "\(text)")
        }
        for text in [HistoryStore.clock(date, locale: gb), OverviewStore.clockTime(date, locale: gb)] {
            #expect(!text.hasSuffix("AM") && !text.hasSuffix("PM"), "\(text)")
        }
    }

    @Test func workingPresetUsesTheCanonicalStateWord() {
        let store = Self.store(with: [
            Self.entry("w", mode: "tool_running"),
            Self.entry("idle", mode: "idle_ready"),
            Self.entry("done", mode: "completed", lifecycle: "completed",
                       outcome: "succeeded", review: "unreviewed"),
        ])
        store.filter = OverviewFilter(preset: .working)
        #expect(store.rows.map(\.id) == ["w"])
    }

    @Test func unreviewedIsAnAxisNotAStateWord() {
        // A completed-but-failed run that nobody acknowledged still counts
        // as unreviewed: the axis is separate from outcome.
        let store = Self.store(with: [
            Self.entry("bad", mode: "completed", lifecycle: "failed",
                       outcome: "failed", review: "unreviewed", freshness: "live"),
            Self.entry("ok", mode: "completed", lifecycle: "completed",
                       outcome: "succeeded", review: "reviewed", freshness: "live"),
        ])
        store.filter = OverviewFilter(preset: .unreviewed)
        #expect(store.rows.map(\.id) == ["bad"])
    }

    @Test func thisProjectMatchesTheCwdTailNotASavedId() {
        let store = Self.store(with: [
            Self.entry("here", cwd: "/Users/x/Code/JR-Bar"),
            Self.entry("there", cwd: "/Users/x/Code/other"),
            Self.entry("nested", cwd: "/Users/x/work/JR-Bar"),
        ])
        store.filter = OverviewFilter(preset: .thisProject, project: "JR-Bar")
        #expect(store.rows.map(\.id).sorted() == ["here", "nested"])
        // Saved filters from before repository folding still find the repository.
        store.filter = OverviewFilter(preset: .thisProject, project: "Code/JR-Bar")
        #expect(store.rows.map(\.id).sorted() == ["here", "nested"])
    }

    @Test func thisMacDropsRemoteRows() {
        let store = Self.store(with: [
            Self.entry("local"), Self.entry("away", remote: true),
        ])
        store.filter = OverviewFilter(preset: .thisMac)
        #expect(store.rows.map(\.id) == ["local"])
    }

    @Test func hiddenRowsStayInTheAllScope() {
        // T13: a session the panel's aging would hide is still a record.
        let store = Self.store(with: [
            Self.entry("shown", visibility: "live"),
            Self.entry("aged", mode: "ended_unconfirmed", lifecycle: "ended",
                       visibility: "hidden", outcome: "unreported",
                       review: "unreviewed", freshness: "delayed"),
        ])
        store.filter = OverviewFilter(preset: .all)
        #expect(store.rows.map(\.id) == ["shown", "aged"])
    }

    // MARK: Search

    @Test func searchCoversTitlesProjectsToolsAndMessages() {
        let row = Self.entry("s1", label: "Fix the flap", cwd: "/x/Code/JR-Bar",
                             tool: "Read", message: "rebased the branch")
        #expect(OverviewStore.matchesSearch(row, "flap"))
        #expect(OverviewStore.matchesSearch(row, "jr-bar"))
        #expect(OverviewStore.matchesSearch(row, "read"))
        #expect(OverviewStore.matchesSearch(row, "rebased"))
        #expect(!OverviewStore.matchesSearch(row, "submarine"))
    }

    @Test func searchComposesWithThePreset() {
        let store = Self.store(with: [
            Self.entry("a", label: "alpha", ask: CoreAsk(session: "a", summary: "?")),
            Self.entry("b", label: "beta", ask: CoreAsk(session: "b", summary: "?")),
        ])
        store.filter = OverviewFilter(preset: .needsMe)
        store.search = "beta"
        #expect(store.rows.map(\.id) == ["b"])
    }

    // MARK: Counts

    @Test func stripCountsTrackTheVisibleRows() {
        let store = Self.store(with: [
            Self.entry("live"),
            Self.entry("ask", ask: CoreAsk(session: "ask", summary: "?")),
            Self.entry("fin", lifecycle: "completed", visibility: "hidden",
                       outcome: "succeeded", review: "unreviewed"),
            Self.entry("gone", lifecycle: "ended", visibility: "hidden",
                       outcome: "unreported", review: "reviewed", freshness: "delayed"),
        ])
        store.filter = OverviewFilter(preset: .all)
        let counts = store.stripCounts
        #expect(counts.live == 2)
        #expect(counts.attention == 1)
        #expect(counts.unreviewed == 1)
        #expect(counts.hidden == 2)
    }

    // MARK: Ordering and keyboard

    @Test func selectionWalksTheVisibleRowsOnly() {
        let store = Self.store(with: [
            Self.entry("a", ask: CoreAsk(session: "a", summary: "?")),
            Self.entry("b"), Self.entry("c"),
        ])
        store.filter = OverviewFilter(preset: .needsMe)
        store.selectedID = nil
        store.moveSelection(by: 1)
        #expect(store.selectedID == "a")   // only "a" matches needs-me
        store.moveSelection(by: 1)
        #expect(store.selectedID == "a")   // clamps at the end
        store.filter = OverviewFilter(preset: .all)
        store.moveSelection(by: 1)
        #expect(store.selectedID == "b")
        store.moveSelection(by: -1)
        #expect(store.selectedID == "a")
    }

    // MARK: Saved filters

    @Test func savedFiltersRoundTripAsDefinitions() {
        let defaults = UserDefaults(suiteName: ScratchDefaults.suiteName("OverviewTests"))!
        let saved = [SavedOverviewFilter(name: "JR-Bar asks",
                                         filter: OverviewFilter(preset: .thisProject, project: "Code/JR-Bar"))]
        OverviewSavedFilters.save(saved, defaults: defaults)
        let loaded = OverviewSavedFilters.load(defaults: defaults)
        #expect(loaded == saved)
        // The saved definition still matches a fresh row — it stored the
        // predicate, not the session ids it happened to see.
        let row = Self.entry("new", cwd: "/Users/x/Code/JR-Bar")
        #expect(loaded[0].filter.matches(row))
    }
}

/// The "make it incredible" pass: the attention-first default sort,
/// the failed axis, the ask-action gate, remote gating, apply-clears-
/// search, the widened search net, the one-pass memo, waiting-age
/// formatting, gap-preserving page merges, kind chips, and the
/// accessibility strings — all over the same roster rows.
@MainActor
@Suite(.temporaryDirectory) struct OverviewIncredibleTests {

    private static func entry(
        _ id: String,
        provider: String = "codex",
        kind: String = "main",
        label: String? = nil,
        cwd: String? = nil,
        mode: String? = "working",
        lifecycle: String? = "active",
        remote: Bool = false,
        ask: CoreAsk? = nil,
        pinned: Bool = false,
        visibility: String? = "live",
        outcome: String? = "none",
        review: String? = "pending",
        freshness: String? = "live",
        parent: String? = nil,
        snoozedUntil: Double? = nil
    ) -> CoreRosterEntry {
        CoreRosterEntry(
            session: CoreSession(
                id: id, provider: provider, kind: kind, parent: parent, label: label, cwd: cwd,
                mode: mode, lifecycle: lifecycle, ask: ask, workers: 0,
                snoozedUntil: snoozedUntil, remote: remote
            ),
            schema: 1, pinned: pinned, visibility: visibility,
            axes: (outcome == nil && review == nil && freshness == nil) ? nil
                : CoreSessionAxes(outcome: outcome, review: review, freshness: freshness)
        )
    }

    private static func store(with rows: [CoreRosterEntry]) -> OverviewStore {
        let store = OverviewStore(core: CoreModel())
        store.roster = rows
        return store
    }

    // MARK: Default sort

    @Test func defaultSortIsWaitingThenFailedThenTheRest() {
        let store = Self.store(with: [
            Self.entry("idle", mode: "idle_ready"),
            Self.entry("working", mode: "tool_running"),
            Self.entry("done", mode: "completed", lifecycle: "completed",
                       outcome: "succeeded", review: "unreviewed"),
            Self.entry("failed", mode: "failed", lifecycle: "failed",
                       outcome: "failed", review: "unreviewed"),
            Self.entry("waiting", ask: CoreAsk(session: "waiting", summary: "?")),
            Self.entry("ended", lifecycle: "ended",
                       outcome: "unreported", review: "reviewed", freshness: "delayed"),
        ])
        store.filter = OverviewFilter(preset: .all)
        // sortRankKey default: the ask row first, then failed, working,
        // done, ended, idle — attention first, failures second.
        #expect(store.sortOrder.first.map { $0.keyPath == \CoreRosterEntry.sortRankKey } == true)
        #expect(store.rows.map(\.id) == ["waiting", "failed", "working", "done", "ended", "idle"])
    }

    // MARK: Failed preset + strip count

    @Test func failedPresetMatchesOutcomeAxisNotLifecycle() {
        let store = Self.store(with: [
            Self.entry("dead", outcome: "failed", review: "unreviewed"),
            Self.entry("ok", lifecycle: "completed", outcome: "succeeded", review: "reviewed"),
        ])
        store.filter = OverviewFilter(preset: .failed)
        #expect(store.rows.map(\.id) == ["dead"])
    }

    @Test func stripCountsReportFailedSeparately() {
        let store = Self.store(with: [
            Self.entry("live"),
            Self.entry("bad", mode: "failed", lifecycle: "failed",
                       outcome: "failed", review: "unreviewed"),
            Self.entry("ok", lifecycle: "completed", outcome: "succeeded",
                       review: "unreviewed"),
        ])
        store.filter = OverviewFilter(preset: .all)
        let counts = store.stripCounts
        #expect(counts.failed == 1)
        // Only the "live" row counts as live: failed and succeeded are
        // both terminal outcomes on the daemon's axis.
        #expect(counts.live == 1)
    }

    // MARK: Ask-action matrix

    @Test func askActionMatrixCoversAnswerableReplyableRemote() {
        let store = Self.store(with: [])
        let open = Self.entry("a", ask: CoreAsk(session: "a", summary: "?"))
        #expect(store.askAction(for: open) == .actionable)
        #expect(store.askDisabledReason(for: open) == nil)
        #expect(!store.canReply(open))   // replyable defaults to false

        let replyable = Self.entry("b", ask: CoreAsk(
            session: "b", summary: "?", replyable: true))
        #expect(store.canReply(replyable))

        let typed = Self.entry("c", ask: CoreAsk(
            session: "c", summary: "?", answerable: false, replyable: true))
        #expect(store.askAction(for: typed) == .notAnswerable)
        #expect(store.askDisabledReason(for: typed) != nil)
        #expect(!store.canReply(typed))

        let away = Self.entry("d", remote: true,
                              ask: CoreAsk(session: "d", summary: "?"))
        #expect(store.askAction(for: away) == .remote)
        #expect(store.askDisabledReason(for: away) != nil)
        #expect(!store.canReply(away))

        let none = Self.entry("e")
        #expect(store.askAction(for: none) == .noAsk)
    }

    // MARK: Remote-row gating

    @Test func remoteRowsCannotBeOpened() {
        let store = Self.store(with: [
            Self.entry("local"), Self.entry("away", remote: true),
        ])
        store.filter = OverviewFilter(preset: .all)
        #expect(store.canOpen(store.rows.first { $0.id == "local" }!))
        #expect(!store.canOpen(store.rows.first { $0.id == "away" }!))
    }

    // MARK: Saved-filter apply clears search

    @Test func applyingSavedFilterClearsStaleSearch() {
        let store = Self.store(with: [Self.entry("a", label: "alpha")])
        store.search = "alpha"
        let saved = SavedOverviewFilter(name: "mine", filter: OverviewFilter(preset: .all))
        store.apply(saved)
        #expect(store.search.isEmpty)
        #expect(store.activeSavedFilter == "mine")
        #expect(store.rows.map(\.id) == ["a"])
    }

    // MARK: Search coverage

    @Test func searchCoversAskAxesKindAndParent() {
        let asked = Self.entry("s1", ask: CoreAsk(session: "s1", summary: "allow port 8080"))
        #expect(OverviewStore.matchesSearch(asked, "8080"))

        let failed = Self.entry("s2", outcome: "failed", review: "unreviewed")
        #expect(OverviewStore.matchesSearch(failed, "failed"))
        #expect(OverviewStore.matchesSearch(failed, "unreviewed"))

        let worker = Self.entry("s3", kind: "worker", parent: "main-session-9")
        #expect(OverviewStore.matchesSearch(worker, "worker"))
        #expect(OverviewStore.matchesSearch(worker, "main-session-9"))
    }

    @Test func workerFilterNarrowsRowsToChildren() {
        let store = Self.store(with: [
            Self.entry("parent"),
            Self.entry("w1", kind: "worker", parent: "parent"),
            Self.entry("w2", kind: "worker", parent: "parent"),
        ])
        store.filter = OverviewFilter(preset: .all)
        store.workerFilter = "parent"
        #expect(store.rows.map(\.id).sorted() == ["w1", "w2"])
    }

    // MARK: Waiting age

    @Test func waitingTextFormatsAskAge() {
        let now = Date()
        let asked = Self.entry("a", ask: CoreAsk(
            session: "a", openedAt: now.timeIntervalSince1970 - 23 * 60, summary: "?"))
        #expect(OverviewStore.waitingText(asked, now: now) == "waiting 23m")
        #expect(OverviewStore.waitingText(Self.entry("b"), now: now) == nil)
    }

    @Test func snoozedChipReadsSnoozedUntil() {
        let now = Date()
        let muted = Self.entry("a", snoozedUntil: now.timeIntervalSince1970 + 3600)
        #expect(OverviewStore.isSnoozed(muted, now: now))
        #expect(OverviewStore.snoozeWakeText(muted)?.hasPrefix("Snoozed until") == true)
        let expired = Self.entry("b", snoozedUntil: now.timeIntervalSince1970 - 60)
        #expect(!OverviewStore.isSnoozed(expired, now: now))
    }

    // MARK: Timeline merge keeps gaps

    @Test func mergingPagesKeepsBothGapsLists() {
        let page = CoreTimelinePage(
            events: [CoreTimelineItem(seq: 10, kind: "message")],
            hasMore: true, nextBefore: 10, total: 30, gaps: ["timeline_item_cap:100"])
        let older = CoreTimelinePage(
            events: [CoreTimelineItem(seq: 5, kind: "tool_use")],
            hasMore: true, nextBefore: 5, total: 30,
            gaps: ["transcript_unreadable", "timeline_item_cap:100"])
        let merged = OverviewStore.mergeTimelinePage(
            older: older, into: page, events: older.events + page.events)
        #expect(merged.gaps == ["timeline_item_cap:100", "transcript_unreadable"])
        #expect(merged.nextBefore == 5)
        #expect(merged.hasMore)
        // refreshTimeline derives the older prefix as timeline.count -
        // merged.events.count — the merged page must carry only the
        // NEWEST page's slice or a refresh silently drops loaded history.
        #expect(merged.events.map(\.seq) == page.events.map(\.seq))
    }

    // MARK: Accessibility strings

    @Test func stateCellSpeaksTheWordAndHowLongAnAskHasWaited() {
        let now = Date()
        let asked = Self.entry("a", ask: CoreAsk(
            session: "a", openedAt: now.timeIntervalSince1970 - 600, summary: "?"))
        #expect(OverviewStateCell.label(asked, now: now) == "\(SessionActivity.waiting.word), waiting 10m")
        let failed = Self.entry("b", outcome: "failed", review: "unreviewed")
        #expect(OverviewStateCell.label(failed, now: now) == "Failed")
        var stale = Self.entry("c")
        stale.session.stale = true
        #expect(OverviewStateCell.label(stale, now: now) == "Stale")
    }

    // MARK: Who needs you, on open

    /// A roster of working agents, those in `asking` with an open ask.
    private static func roster(_ ids: [String], asking: Set<String> = []) throws -> CoreRoster {
        let rows = ids.map { id in
            let ask = asking.contains(id)
                ? #","ask":{"summary":"Run a command","answerable":true,"request":"r-\#(id)"}"# : ""
            return #"{"id":"\#(id)","provider":"claude","mode":"working"\#(ask)}"#
        }
        return try JSONDecoder().decode(CoreRoster.self, from: Data(#"{"sessions":[\#(rows.joined(separator: ","))]}"#.utf8))
    }

    private static func store(_ roster: CoreRoster) -> OverviewStore {
        let store = OverviewStore(core: CoreModel())
        store.fetchRoster = { roster }
        store.filter = OverviewFilter(preset: .all)
        return store
    }

    @Test func openingSelectsTheFirstAgentThatNeedsYou() async throws {
        let store = Self.store(try Self.roster(["a", "b", "c"], asking: ["b", "c"]))
        store.windowDidOpen()
        defer { store.windowDidClose() }
        await store.load()
        #expect(store.selectedID == "b")
        #expect(store.showsInspector)
    }

    @Test func anAskThatArrivesLaterNeverMovesTheSelection() async throws {
        let store = Self.store(try Self.roster(["a", "b"]))
        store.windowDidOpen()
        defer { store.windowDidClose() }
        await store.load()
        #expect(store.selectedID == nil)
        #expect(!store.showsInspector, "nothing to say, so no right side")
        let asking = try Self.roster(["a", "b"], asking: ["a"])
        store.fetchRoster = { asking }
        await store.load()
        #expect(store.selectedID == nil)
        store.selectionChanged(to: ["b"])
        // The dock icon or a shortcut shows the open window again.
        store.windowDidOpen()
        await store.load()
        #expect(store.selectedID == "b")
    }

    @Test func openingOnASessionKeepsThatSession() async throws {
        let roster = try Self.roster(["a", "b"], asking: ["a"])
        for loadedBefore in [false, true] {
            let store = Self.store(roster)
            if loadedBefore { store.roster = roster.sessions }
            store.reveal("b")
            store.windowDidOpen()
            await store.load()
            #expect(store.selectedID == "b")
            store.windowDidClose()
        }
    }

    @Test func aRowPickedBeforeTheRosterLandsIsKept() async throws {
        let roster = try Self.roster(["a", "b"], asking: ["a"])
        let store = Self.store(roster)
        store.roster = roster.sessions
        store.windowDidOpen()
        defer { store.windowDidClose() }
        store.selectionChanged(to: ["b"])
        await store.load()
        #expect(store.selectedID == "b")
    }

    // MARK: Connections

    @Test func theStripListsOnlyWhatIsNotConnected() {
        let core = CoreModel()
        core.handle(.connected)
        func apply(dot connected: Bool) {
            core.apply(.state(CoreState(devices: [
                CoreDevice(id: "bar", kind: "screen_bar", name: "Screen Bar", connected: true),
                CoreDevice(id: "dot", kind: "dot", name: "PulseDot", connected: connected),
            ], usage: CoreUsage(providers: [CoreProviderUsage(id: "grok", windows: [], state: "no_quota_source")]))))
        }
        let store = OverviewStore(core: core)
        apply(dot: true)
        #expect(store.troubledLinks.isEmpty)
        apply(dot: false)
        #expect(store.troubledLinks.map(\.title) == ["PulseDot"])
        core.handle(.disconnected(reason: "closed"))
        #expect(store.troubledLinks.map(\.id) == ["core"], "with the service gone, that is the one thing to say")
    }

    @Test func chipLabelIncludesToneAndSubtitle() {
        let link = OverviewLink(
            id: "core", group: .core, symbol: "bolt",
            title: "Background service 0.9.8", subtitle: "connected",
            tone: .good, facts: [])
        #expect(OverviewView.chipLabel(link) == "Background service: Background service 0.9.8, connected, good")
    }
}

/// The export preview/write path: the previewed bytes are the saved ones.
@MainActor
@Suite(.temporaryDirectory) struct OverviewExportTests {
    @Test func saveExportWritesThePreviewedDocument() throws {
        let store = OverviewStore(core: CoreModel())
        store.exportPreview = (
            .object(["t": .string("audit_export"), "counts": .object(["total": .number(3)])]),
            "# audit\n"
        )
        let dir = TestTemporaryDirectory.currentURL.appending(path: UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let jsonURL = dir.appending(path: "audit.json")
        try store.saveExport(to: jsonURL, markdown: false)
        let saved = try JSONSerialization.jsonObject(with: Data(contentsOf: jsonURL)) as? [String: Any]
        #expect(saved?["t"] as? String == "audit_export")

        let mdURL = dir.appending(path: "audit.md")
        try store.saveExport(to: mdURL, markdown: true)
        let savedMD = try String(decoding: Data(contentsOf: mdURL), as: UTF8.self)
        #expect(savedMD == "# audit\n")
    }

    @Test("Compare's durations keep seconds only under a minute", arguments: [
        (45.0, "45s"), (95.0, "1m"), (119.0, "1m"), (150.4, "2m"),
        (3599.0, "59m"), (5399.0, "1h 29m"), (5400.0, "1h 30m"),
    ])
    func compareDuration(seconds: Double, text: String) {
        #expect(CompareRunsSheet.durationText(seconds) == text)
    }
}
