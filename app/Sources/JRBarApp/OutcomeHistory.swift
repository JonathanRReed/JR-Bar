import JRBarCore
import JRBarUI
import SwiftUI

struct OutcomeHistory: View {
    @ViewState private var store: OutcomeStore
    let review: Bool

    init(core: CoreModel, review: Bool) {
        self.review = review
        let model = OutcomeStore(core: core)
        model.review = review
        _store = ViewState(initialValue: model)
    }

    var body: some View {
        OutcomeContent(store: store, review: review, hideAlias: store.core.state?.usage?.privacyMode != false)
            .task(id: store.core.hello) { await store.reload(reset: true) }
            .onChange(of: store.core.connection) {
                if !store.core.connection.isConnected { Task { await store.reload() } }
            }
            .onChange(of: store.core.eventSequence) { previous, _ in
                if store.report?.enabled == true, store.core.events(after: previous).contains(where: { $0.kind == "completed" }) {
                    Task { await store.reload(background: true) }
                }
            }
            .onReceive(NotificationCenter.default.publisher(for: .outcomePreferencesChanged, object: store.core)) { _ in
                store.report = nil
                store.savedChange = nil
                store.notice = nil
                Task { await store.reload(reset: true) }
            }
    }
}

struct OutcomeContent: View {
    @Bindable var store: OutcomeStore
    let review: Bool
    let hideAlias: Bool
    @ViewState private var tasks = false

    var body: some View {
        VStack(spacing: 0) {
            controls
            if let error = store.error {
                WindowNoticeRow(symbol: "exclamationmark.triangle", tint: Tone.failure.color, text: error) {
                    Button("Retry") { refresh() }
                }.padding(10)
            }
            Divider()
            if let report = store.report {
                if !report.enabled {
                    WindowNoticeRow(symbol: "pause", text: "Tracking is off. Turn on Track outcomes in Settings › Advanced › Privacy.")
                        .padding(10)
                }
                if review || tasks {
                    if report.rows.isEmpty {
                        WindowEmptyState(symbol: "checkmark", title: store.queue ? "Nothing waiting for review" : "No tasks here",
                            text: review ? "Choose All to see retained tasks and their decisions." : "Try a different date range.")
                    } else {
                        taskList(report)
                    }
                } else {
                    OutcomeSummary(report: report)
                }
            } else if store.loading {
                ProgressView("Loading outcomes…").frame(maxWidth: .infinity, maxHeight: .infinity)
            } else { Spacer() }
        }
        .jrbarType(.body)
    }

    private var controls: some View {
        VStack(spacing: 8) {
            HStack(spacing: 10) {
                if review {
                    Picker("Review", selection: $store.filter) {
                        Text("Pending").tag(OutcomeStore.Filter.pending)
                        Text("Needs work").tag(OutcomeStore.Filter.needsWork)
                        Text("All").tag(OutcomeStore.Filter.all)
                    }
                    .onChange(of: store.filter) { refresh(reset: true) }
                    if let report = store.report {
                        Text("\(report.total) \(report.total == 1 ? "task" : "tasks")").foregroundStyle(.secondary).monospacedDigit()
                    }
                } else {
                    Picker("Date range", selection: $store.period) {
                        ForEach(OutcomeStore.Period.allCases, id: \.self) { Text($0.title).tag($0) }
                    }
                    .onChange(of: store.period) { refresh(reset: true) }
                }
                Spacer(minLength: 2)
                if store.loading || store.saving { ProgressView().controlSize(.small) }
                if review, let notice = store.notice {
                    Text(notice).foregroundStyle(.secondary)
                    if store.savedChange != nil {
                        Button("Undo") { store.undoLast() }.buttonStyle(.link)
                            .accessibilityLabel("Undo the last review change")
                            .help("Undo the last review change").keyboardShortcut("z", modifiers: .command)
                    }
                }
                if !review {
                    Picker("Show", selection: $tasks) {
                        Text("Summary").tag(false)
                        Text("Tasks").tag(true)
                    }
                }
                Button { refresh() } label: { Label("Refresh outcomes", systemImage: "arrow.clockwise") }
                    .labelStyle(.iconOnly).keyboardShortcut("r", modifiers: .command)
            }
            .labelsHidden().pickerStyle(.segmented).fixedSize(horizontal: false, vertical: true)
            if !review && store.period == .custom {
                HStack {
                    DatePicker("From", selection: $store.start, in: ...store.end, displayedComponents: .date)
                    DatePicker("Through", selection: $store.end, in: store.start..., displayedComponents: .date)
                    Spacer()
                }
                .fixedSize(horizontal: false, vertical: true)
                .onChange(of: store.start) { refresh(reset: true) }
                .onChange(of: store.end) { refresh(reset: true) }
            }
        }
        .disabled(store.saving).padding(.horizontal, 14).padding(.vertical, 10)
    }

    private func taskList(_ report: OutcomeReport) -> some View {
        HStack(spacing: 0) {
            VStack(spacing: 0) {
                List(report.rows, selection: $store.selection) { row in
                    let style = ProviderStyle.style(for: row.provider)
                    HStack(spacing: 9) {
                        ProviderTile(style: style, size: 22)
                        VStack(alignment: .leading, spacing: 3) {
                            Text(row.title(hideAlias: hideAlias)).fontWeight(.medium).lineLimit(1)
                            Text("\(style.name) · \(report.timestamp(review ? row.latest : row.completed_at))")
                                .lineLimit(1).minimumScaleFactor(0.85)
                            Text("\(row.stateLabel) · \(row.attempts) \(row.attempts == 1 ? "attempt" : "attempts")")
                                .foregroundStyle(.secondary)
                        }.jrbarType(.callout)
                    }
                    .accessibilityElement(children: .combine)
                    .padding(.vertical, 4).tag(row.id)
                }
                .listStyle(.inset)
                .accessibilityLabel(review ? "Tasks for review" : "Tasks in this report")
                if report.total > report.rows.count {
                    HStack {
                        Button("Previous") { store.offset -= OutcomeStore.pageSize; refresh() }.disabled(report.offset == 0)
                        Text("\(report.offset + 1) of \(report.total)").monospacedDigit()
                        Button("Next") { store.offset += OutcomeStore.pageSize; refresh() }
                            .disabled(report.offset + report.rows.count >= report.total)
                    }
                    .controlSize(.small).padding(8).disabled(store.loading)
                }
            }
            .frame(minWidth: 215, idealWidth: 285, maxWidth: 380)
            Divider()
            if let row = report.rows.first(where: { $0.id == store.selection }) {
                OutcomeInspector(row: row, store: store, hideAlias: hideAlias)
                    .id("\(row.id)-\(hideAlias)")
                    .frame(minWidth: 315, maxWidth: .infinity)
            } else {
                Text("Select a task").foregroundStyle(.secondary).frame(maxWidth: .infinity)
            }
        }
    }

    private func refresh(reset: Bool = false) {
        store.notice = nil
        Task { await store.reload(reset: reset) }
    }
}
