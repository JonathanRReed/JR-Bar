import JRBarCore
import JRBarUI
import SwiftUI

/// History's Review and Outcomes pages.
struct OutcomeHistory: View {
    @ViewState private var store: OutcomeStore
    let review: Bool

    init(core: CoreModel, review: Bool) {
        self.review = review
        _store = ViewState(initialValue: OutcomeStore(core: core))
    }

    var body: some View {
        Group {
            if review { OutcomeReviewPage(store: store) } else { OutcomeReportPage(store: store) }
        }
        .jrbarType(.body)
        .task(id: store.core.hello) { await load(reset: true) }
        .onChange(of: store.core.connection) {
            if !store.core.connection.isConnected { Task { await load() } }
        }
        .onChange(of: store.core.eventSequence) { previous, _ in
            if store.core.events(after: previous).contains(where: { $0.kind == "completed" }) {
                Task { await load() }
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .outcomePreferencesChanged, object: store.core)) { _ in
            Task { await load(reset: true) }
        }
    }

    private func load(reset: Bool = false) async {
        if review { await store.reloadReview(reset: reset) } else { await store.reloadReport() }
    }
}

/// The bar above either page, and what is wrong when something is.
private struct OutcomeHeader<Controls: View>: View {
    let store: OutcomeStore
    let enabled: Bool?
    let refresh: () async -> Void
    @ViewBuilder let controls: Controls

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                controls
                if store.loading { ProgressView().controlSize(.small) }
                Button { Task { await refresh() } } label: { Label("Refresh", systemImage: "arrow.clockwise") }
                    .labelStyle(.iconOnly).keyboardShortcut("r", modifiers: .command)
            }
            .labelsHidden().pickerStyle(.segmented).fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 14).padding(.vertical, 10)
            if let error = store.error {
                WindowNoticeRow(symbol: "exclamationmark.triangle", tint: Tone.failure.color, text: error) {
                    Button("Retry") { Task { await refresh() } }
                }
                .padding([.horizontal, .bottom], 10)
            }
            if enabled == false {
                WindowNoticeRow(symbol: "pause", text: "Tracking is off. Turn on Track outcomes in Settings › Advanced › Privacy.")
                    .padding([.horizontal, .bottom], 10)
            }
            Divider()
        }
    }
}

struct OutcomeReviewPage: View {
    @Bindable var store: OutcomeStore
    @FocusState private var listFocused: Bool
    @ViewState private var openFailure: String?

    var body: some View {
        VStack(spacing: 0) {
            OutcomeHeader(store: store, enabled: store.review?.enabled, refresh: { await store.reloadReview() }) {
                Picker("Show", selection: $store.all) {
                    Text("To review").tag(false)
                    Text("All").tag(true)
                }
                .fixedSize()
                .onChange(of: store.all) { Task { await store.reloadReview(reset: true) } }
                if let review = store.review {
                    Text(count(review)).foregroundStyle(.secondary).monospacedDigit()
                }
                Spacer(minLength: 2)
                Button("Undo") { store.undo() }
                    .disabled(!store.canUndo).keyboardShortcut("z", modifiers: .command)
                    .help("Take back the last answer (⌘Z)")
            }
            if let review = store.review {
                if review.rows.isEmpty {
                    WindowEmptyState(symbol: "checkmark", title: store.all ? "No sessions yet" : "Nothing to review",
                        text: store.all ? "A session appears here after it finishes its first turn."
                            : "Finished sessions wait here for seven days. Choose All to see the rest.")
                } else {
                    list(review.rows)
                    Divider()
                    actions
                }
            } else if store.loading {
                ProgressView("Loading sessions…").frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                Spacer()
            }
        }
    }

    private func count(_ review: OutcomeReview) -> String {
        if review.total > review.rows.count { return "Newest \(review.rows.count) of \(review.total) sessions" }
        return review.total == 1 ? "1 session" : "\(review.total) sessions"
    }

    private func list(_ rows: [OutcomeRow]) -> some View {
        List(rows, selection: $store.selection) { row in
            OutcomeRowView(row: row, showsState: store.all).tag(row.id)
        }
        .listStyle(.inset)
        .focused($listFocused)
        .onAppear { listFocused = true }
        .onChange(of: store.selection) { openFailure = nil }
        .accessibilityLabel("Sessions")
    }

    private var actions: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(openFailure ?? store.selected?.turnTimes ?? "Select a session")
                .foregroundStyle(openFailure == nil ? AnyShapeStyle(.secondary) : AnyShapeStyle(Tone.failure.color))
                .jrbarType(.callout).lineLimit(1).truncationMode(.tail)
            HStack(spacing: 8) {
                answer("Kept", .kept, key: "k")
                answer("Not kept", .not_kept, key: "n")
                answer("Skip", .skipped, key: "s")
                Spacer(minLength: 2)
                if let session = store.liveSession {
                    Button("Open session") {
                        Task { openFailure = await SessionOpener.open(session.id) }
                    }
                }
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 10)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func answer(_ title: String, _ state: OutcomeState, key: Character) -> some View {
        Button { store.answer(state) } label: {
            HStack(spacing: 6) {
                Text(title)
                Text(String(key).uppercased()).foregroundStyle(.secondary).jrbarType(.caption)
            }
        }
        .keyboardShortcut(KeyEquivalent(key), modifiers: [])
        .disabled(!store.canAnswer || store.selected == nil || store.selected?.state == state)
        .accessibilityLabel(title)
        .help("\(title) (\(String(key).uppercased()))")
    }
}

private struct OutcomeRowView: View {
    let row: OutcomeRow
    let showsState: Bool

    var body: some View {
        let style = ProviderStyle.style(for: row.provider)
        HStack(spacing: 10) {
            ProviderTile(style: style, size: 22)
            VStack(alignment: .leading, spacing: 3) {
                Text(row.name).fontWeight(.medium).lineLimit(1).help(row.name)
                Text(row.detail).foregroundStyle(.secondary).jrbarType(.callout).lineLimit(1)
            }
            Spacer(minLength: 12)
            VStack(alignment: .trailing, spacing: 3) {
                if showsState { Text(row.state.label).fontWeight(row.state == .unreviewed ? .regular : .medium) }
                Text(row.evidence.text).foregroundStyle(.secondary)
            }
            .jrbarType(.callout).lineLimit(1).fixedSize()
        }
        .monospacedDigit()
        .padding(.vertical, 4)
        .accessibilityElement(children: .combine)
        .accessibilityLabel([style.name, row.name, row.detail, showsState ? row.state.label : nil, row.evidence.text]
            .compactMap(\.self).joined(separator: ", "))
    }
}

struct OutcomeReportPage: View {
    @Bindable var store: OutcomeStore

    var body: some View {
        VStack(spacing: 0) {
            OutcomeHeader(store: store, enabled: store.report?.enabled, refresh: { await store.reloadReport() }) {
                Picker("Date range", selection: $store.days) {
                    Text("7 days").tag(7)
                    Text("30 days").tag(30)
                }
                .fixedSize()
                .onChange(of: store.days) { Task { await store.reloadReport() } }
                Spacer(minLength: 2)
            }
            if let report = store.report {
                ScrollView { content(report) }
            } else if store.loading {
                ProgressView("Loading outcomes…").frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                Spacer()
            }
        }
    }

    private func content(_ report: OutcomeReport) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(report.sentence).jrbarType(.heading).fixedSize(horizontal: false, vertical: true)
            if let start = report.complete_from {
                Text("Records are complete only from \(OutcomeRow.time(start)).").foregroundStyle(.secondary)
            }
            if !report.projects.isEmpty { table(report) }
        }
        .monospacedDigit()
        .padding(.horizontal, 18).padding(.vertical, 14)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func table(_ report: OutcomeReport) -> some View {
        Grid(alignment: .trailing, horizontalSpacing: 22, verticalSpacing: 9) {
            GridRow {
                Text("Project").frame(maxWidth: .infinity, alignment: .leading)
                ForEach(["Kept", "Not kept", "Skipped", "Not reviewed"], id: \.self) { Text($0) }
            }
            .foregroundStyle(.secondary).jrbarType(.callout)
            Divider()
            ForEach(report.projects, id: \.project) { line in
                let name = line.project ?? "Unknown project"
                GridRow {
                    Text(name).lineLimit(1).help(name).frame(maxWidth: .infinity, alignment: .leading)
                    Text("\(line.kept)")
                    Text("\(line.not_kept)")
                    Text("\(line.skipped)")
                    Text("\(line.unreviewed)")
                }
                .accessibilityElement(children: .combine)
                .accessibilityLabel(
                    "\(name), \(line.kept) kept, \(line.not_kept) not kept, \(line.skipped) skipped, \(line.unreviewed) not reviewed")
            }
        }
    }
}
