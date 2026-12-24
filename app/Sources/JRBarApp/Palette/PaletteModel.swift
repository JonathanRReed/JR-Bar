import Foundation
import JRBarCore
import Observation

/// The palette's live state: the rows the sources gave at open, the
/// query, the arranged list, the selection, and the ⌘K action panel.
/// Plain and main-actor — the controller drives it, the view reads it,
/// and every rule here runs in a test without a window.
///
/// `@Observable` rather than view `@State`: the CLT toolchain lacks the
/// SwiftUIMacros plugin, so the model — not the view — owns the query.
@MainActor
@Observable
final class PaletteModel {
    /// Every row the sources offered at open.
    private(set) var items: [PaletteItem] = []
    /// `items` folded for the matcher, in the same order — once per
    /// load or reload, so a keystroke folds only the query.
    @ObservationIgnored private var foldedItems: [PaletteRanking.FoldedItem] = []
    /// Rows a slower source found for the current query — the front
    /// app's menu items, History's matches. Listed after the
    /// ranked results, each source under its own heading.
    private(set) var searchResults: [PaletteItem] = []
    /// The query the search results belong to; a late answer for an
    /// older query is dropped rather than shown under the wrong words.
    private(set) var searchedQuery = ""
    private(set) var searching = false {
        didSet { if searching != oldValue { searchingSince = searching ? clock() : nil } }
    }
    /// When the slower sources started reading — the wait rule's clock
    /// (an orb in the footer from 2 s, a beam under the field from 3 s);
    /// nil while none is reading.
    private(set) var searchingSince: Date?
    /// The clock `searchingSince` reads; tests drive their own.
    @ObservationIgnored var clock: @MainActor () -> Date = { Date() }
    var usage = PaletteUsage()
    var now = Date()
    /// The rows a query spells with an argument ("quiet 45m"), asked on
    /// every refilter — the controller points it at its sources.
    var typedRows: @MainActor (String) -> [PaletteItem] = { _ in [] }

    var query = "" {
        didSet {
            guard query != oldValue else { return }
            closeActions()
            if Self.trimmed(query) != Self.trimmed(searchedQuery) { searchResults = [] }
            refilter(keepSelection: false)
        }
    }

    private(set) var sections: [PaletteListSection] = []
    /// The same rows flattened in drawn order — what ↑/↓ walk.
    private(set) var rows: [PaletteItem] = []
    private(set) var selectedID: String?

    // MARK: Action panel (⌘K)

    private(set) var actionsOpen = false
    var actionQuery = "" {
        didSet { actionSelection = 0 }
    }
    private(set) var actionSelection = 0

    // MARK: A verb's words (PaletteInput)

    /// The row and verb whose field is open, by id — the row may be
    /// re-ranked or re-gathered underneath without losing its place.
    struct InputTarget: Equatable {
        let rowID: String
        let actionID: String
        let identity: String?

        init(rowID: String, actionID: String, identity: String? = nil) {
            self.rowID = rowID
            self.actionID = actionID
            self.identity = identity
        }
    }

    private(set) var inputTarget: InputTarget?
    /// What has been typed into the verb's field.
    var inputText = ""
    var inputActive: Bool { inputTarget != nil }

    // MARK: Loading

    /// Counts loads — one per open. The kept panel's view hears a new
    /// open by it and puts the cursor back in the field.
    private(set) var opens = 0

    func load(items: [PaletteItem], usage: PaletteUsage, now: Date = Date()) {
        opens += 1
        self.items = items
        foldedItems = items.map(PaletteRanking.FoldedItem.init)
        self.usage = usage
        self.now = now
        searchResults = []
        searchedQuery = ""
        searching = false
        actionsOpen = false
        actionQuery = ""
        endInput()
        query = ""
        refilter(keepSelection: false)
    }

    /// Fresh rows from the same sources while the palette stays up — an
    /// ask that lands mid-search appears under Needs You, a toggle's
    /// read-back settles its tag. The query, History's hits, the
    /// selection and an open action panel all stay where they were; the
    /// panel folds only if its row went away, and so does a verb's
    /// field — an ask answered in its own window takes its Reply with it.
    func reload(items: [PaletteItem]) {
        self.items = items
        foldedItems = items.map(PaletteRanking.FoldedItem.init)
        refilter(keepSelection: true)
        if inputActive, inputAction == nil { endInput() }
    }

    /// The slower sources' answers so far. Kept only while the query
    /// still reads the same; the selection stays on the row it was on,
    /// so a hit landing mid-arrow never yanks the highlight. `finished`
    /// is false while a source is still reading — its answer lands in
    /// its own place when it comes.
    func setSearchResults(_ results: [PaletteItem], for query: String, finished: Bool = true) {
        guard Self.trimmed(query) == Self.trimmed(self.query) else { return }
        searchResults = results
        searchedQuery = query
        searching = !finished
        refilter(keepSelection: true)
    }

    /// The wait's clock runs from when the slower sources start reading
    /// until they are done (`searching`'s own edges): typing on while
    /// they read is the same wait, so the orb and the beam stay put
    /// rather than drop out and come back.
    func noteSearching(_ on: Bool) { searching = on }

    func refilter(keepSelection: Bool) {
        let previous = selectedID
        let previousAskID = selected?.askID
        let previousActionID = actionsOpen ? selectedAction?.id : nil
        let trimmedQuery = Self.trimmed(query)
        let typed = trimmedQuery.isEmpty ? [] : typedRows(trimmedQuery)
        var arranged = PaletteRanking.arrange(items, folded: foldedItems, typed: typed, query: query,
                                              usage: usage, now: now)
        if !Self.trimmed(query).isEmpty, !searchResults.isEmpty {
            // Each slower source's hits under its own heading — the
            // frontmost app's menus, then History — in source order.
            var order: [PaletteSection] = []
            var groups: [PaletteSection: [PaletteItem]] = [:]
            for item in searchResults {
                if groups[item.section] == nil { order.append(item.section) }
                groups[item.section, default: []].append(item)
            }
            arranged += order.map { PaletteListSection(section: $0, items: groups[$0] ?? []) }
        }
        sections = arranged
        rows = arranged.flatMap(\.items)
        if keepSelection, let previous, rows.contains(where: { $0.id == previous && $0.askID == previousAskID }) {
            selectedID = previous
        } else if keepSelection {
            // The row went away under the person's fingers. ⌘↩ approves an
            // ask, so the highlight never falls on one by itself.
            selectedID = rows.first { !$0.urgent }?.id
        } else {
            selectedID = rows.first?.id
        }
        if actionsOpen {
            guard selectedID == previous, let selected, !selected.actions.isEmpty else {
                closeActions()
                return
            }
            // A refresh may remove or reorder verbs while their panel is
            // open. Keep the same verb when it survives, otherwise keep
            // the highlight within the remaining filtered actions.
            let actions = visibleActions
            actionSelection = actions.firstIndex { $0.id == previousActionID }
                ?? min(actionSelection, max(0, actions.count - 1))
        }
    }

    // MARK: Selection

    var selected: PaletteItem? {
        guard let selectedID else { return nil }
        return rows.first { $0.id == selectedID }
    }

    var selectedIndex: Int? {
        guard let selectedID else { return nil }
        return rows.firstIndex { $0.id == selectedID }
    }

    /// ↑/↓ — wrapping, the way the old command bar did, so ↑ from the
    /// top lands on the last row.
    func move(_ delta: Int) {
        guard !rows.isEmpty else { selectedID = nil; return }
        let current = selectedIndex ?? (delta > 0 ? -1 : 0)
        let next = ((current + delta) % rows.count + rows.count) % rows.count
        selectedID = rows[next].id
    }

    /// Page ↑/↓ — clamped, not wrapped: paging past the end stops there.
    func page(_ delta: Int) {
        guard !rows.isEmpty else { return }
        let current = selectedIndex ?? 0
        selectedID = rows[min(rows.count - 1, max(0, current + delta))].id
    }

    func select(id: String) {
        guard rows.contains(where: { $0.id == id }) else { return }
        selectedID = id
    }

    // MARK: Action panel

    @discardableResult
    func openActions() -> Bool {
        guard let selected, !selected.actions.isEmpty else { return false }
        actionQuery = ""
        actionSelection = 0
        actionsOpen = true
        return true
    }

    func closeActions() {
        actionsOpen = false
        actionQuery = ""
        actionSelection = 0
    }

    var visibleActions: [PaletteAction] {
        guard let selected else { return [] }
        return PaletteRanking.filterActions(selected.actions, query: actionQuery)
    }

    func moveAction(_ delta: Int) {
        let count = visibleActions.count
        guard count > 0 else { actionSelection = 0; return }
        actionSelection = ((actionSelection + delta) % count + count) % count
    }

    var selectedAction: PaletteAction? {
        let visible = visibleActions
        return visible.indices.contains(actionSelection) ? visible[actionSelection] : nil
    }

    // MARK: A verb's field

    /// Open `action`'s field on `item`: the action panel folds, the
    /// field starts from the verb's draft, and the query waits
    /// untouched for ⎋. False for a verb that takes no words.
    @discardableResult
    func beginInput(_ action: PaletteAction, of item: PaletteItem) -> Bool {
        guard let input = action.input else { return false }
        closeActions()
        inputTarget = InputTarget(rowID: item.id, actionID: action.id, identity: input.identity)
        inputText = input.initial()
        selectedID = item.id
        return true
    }

    func endInput() {
        inputTarget = nil
        inputText = ""
    }

    /// The row the open field belongs to, found wherever it lives now —
    /// ranked, re-gathered or a slower source's hit.
    var inputItem: PaletteItem? {
        guard let target = inputTarget else { return nil }
        return rows.first { $0.id == target.rowID }
            ?? items.first { $0.id == target.rowID }
            ?? searchResults.first { $0.id == target.rowID }
    }

    var inputAction: PaletteAction? {
        guard let target = inputTarget else { return nil }
        return inputItem?.actions.first { action in
            guard action.id == target.actionID, let input = action.input else { return false }
            return input.identity == target.identity
        }
    }

    // MARK: Helpers

    nonisolated static func trimmed(_ text: String) -> String {
        text.trimmingCharacters(in: .whitespaces)
    }
}

/// The slower sources' answers for one query: they arrive in any order
/// and are listed in source order, each in its own place as it lands.
struct PaletteSearchAnswers {
    private var slots: [[PaletteItem]?]

    init(count: Int) { slots = Array(repeating: nil, count: max(0, count)) }

    mutating func record(_ items: [PaletteItem], at index: Int) {
        guard slots.indices.contains(index) else { return }
        slots[index] = items
    }

    var items: [PaletteItem] { slots.compactMap { $0 }.flatMap { $0 } }
    /// Every source has answered.
    var isComplete: Bool { slots.allSatisfy { $0 != nil } }
}

/// One query's reads, shared by the per-source tasks that fill it.
@MainActor
final class PaletteSearchRun {
    var answers: PaletteSearchAnswers

    init(count: Int) { answers = PaletteSearchAnswers(count: count) }
}
