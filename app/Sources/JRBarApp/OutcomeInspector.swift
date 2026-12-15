import JRBarCore
import JRBarUI
import SwiftUI

struct OutcomeInspector: View {
    let row: OutcomeRow
    let store: OutcomeStore
    let hideAlias: Bool
    @ViewState private var minutes = ""
    @ViewState private var alias: String
    @ViewState private var category: String
    @ViewState private var showingLink = false
    @ViewState private var openFailure: String?
    @ViewState private var correcting = false
    @ViewState private var correction = ""

    init(row: OutcomeRow, store: OutcomeStore, hideAlias: Bool) {
        self.row = row
        self.store = store
        self.hideAlias = hideAlias
        _alias = ViewState(initialValue: hideAlias ? "" : row.alias ?? "")
        _category = ViewState(initialValue: row.category ?? "")
    }

    private var canReview: Bool { row.state == "needs_work" || row.state == "unreviewed" }
    private var validTime: Bool { minutes.isEmpty || Int(minutes).map { (0...1440).contains($0) } == true }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(row.title(hideAlias: hideAlias)).jrbarType(.heading).textSelection(.enabled)
                    Text("\(row.stateLabel) · \(store.report?.timestamp(row.completed_at) ?? "")")
                        .foregroundStyle(.secondary)
                }
                .accessibilityElement(children: .combine)
                if let session = row.match(in: store.core.sessions) {
                    Button("Open session") {
                        Task { openFailure = await SessionOpener.open(session.id) }
                    }
                    .buttonStyle(.link)
                    .help("Open the session that produced the latest attempt")
                    if let openFailure { Text(openFailure).foregroundStyle(Tone.failure.color) }
                }
                if row.latest != row.completed_at {
                    Text("Latest attempt · \(store.report?.timestamp(row.latest) ?? "")")
                        .foregroundStyle(.secondary).jrbarType(.callout)
                }
                HStack(spacing: 16) {
                    metric("Attempts", "\(row.attempts)")
                    metric("Sessions", row.sessions.map(String.init) ?? "Unknown")
                    metric("Workers", "\(row.children)")
                    metric("Minutes", row.minutes.map(String.init) ?? "Unknown")
                }
                Divider()
                if !hideAlias {
                    TextField("Local alias", text: $alias, prompt: Text("Local alias (optional)"))
                        .textFieldStyle(.roundedBorder)
                        .accessibilityLabel("Local task alias")
                        .onChange(of: alias) { _, value in alias = String(value.prefix(80)) }
                }
                Picker("Category", selection: $category) {
                    Text("Uncategorized").tag("")
                    ForEach(["code", "writing", "research", "other"], id: \.self) {
                        Text($0.capitalized).tag($0)
                    }
                }
                .accessibilityLabel("Task category")
                if canReview {
                    LabeledContent("Active review minutes") {
                        TextField("Minutes for this decision", text: $minutes, prompt: Text("Unknown"))
                            .accessibilityLabel("Active minutes for this review")
                            .accessibilityHint("Leave blank if unknown. Enter zero for no time spent.")
                            .labelsHidden().frame(width: 86).multilineTextAlignment(.trailing)
                    }
                    if !validTime {
                        Text("Enter 0 to 1440 whole minutes or leave blank.").foregroundStyle(Tone.failure.color)
                    }
                    HStack {
                        Button("Accept") { save("accept") }
                            .keyboardShortcut(.return, modifiers: .command)
                            .buttonStyle(.borderedProminent)
                        Button("Needs work") { save("needs_work") }
                        Button("Discard") { save("discard") }
                    }
                    .disabled(!validTime || correcting)
                }
                HStack {
                    if row.state == "accepted" {
                        Button("Reopen") { store.decide(row, action: "reopen") }
                    }
                    if row.state == "unreviewed" {
                        Button("Link to task…") { showingLink = true }
                    }
                    if canReview { Button("Ignore") { store.decide(row, action: "ignore") } }
                    if !metadata.isEmpty { Button("Save details") { save("edit") } }
                }
                .controlSize(.small)
                if !row.history.isEmpty {
                    Divider()
                    HStack {
                        Text("Review history").jrbarType(.headline)
                        Spacer()
                        Button("Undo") { store.decide(row, action: "undo") }
                            .disabled(!row.history.contains { !$0.undone })
                            .accessibilityLabel("Undo the last change to this task")
                            .help("Undo the last change to this task")
                    }
                    if let latest = row.history.last(where: {
                        !$0.undone && ["accept", "needs_work", "discard"].contains($0.action)
                    }) {
                        if correcting {
                            HStack {
                                TextField("Last review minutes", text: $correction, prompt: Text("Unknown"))
                                    .textFieldStyle(.roundedBorder)
                                    .accessibilityLabel("Minutes for the last review")
                                Button("Save") {
                                    let value = Int(correction).map { JSONValue.number(Double($0)) } ?? .null
                                    store.decide(row, action: "edit", fields: ["minutes": value])
                                }
                                .keyboardShortcut(.return, modifiers: .command)
                                .disabled(!correction.isEmpty && !(Int(correction).map { (0...1440).contains($0) } ?? false))
                                Button("Cancel") { correcting = false }
                            }
                        } else {
                            Button("Correct last review time…") {
                                correction = latest.minutes.map(String.init) ?? ""
                                correcting = true
                            }.buttonStyle(.link)
                        }
                    }
                    ForEach(Array(row.history.enumerated().reversed()), id: \.offset) { _, entry in
                        VStack(alignment: .leading, spacing: 2) {
                            HStack {
                                Text(entry.action.replacingOccurrences(of: "_", with: " ").capitalized)
                                if entry.undone { Text("Undone").foregroundStyle(.secondary) }
                                Spacer()
                                if entry.action != "edit", let value = entry.minutes { Text("\(value) minutes") }
                            }
                            Text(store.report?.timestamp(entry.at) ?? "").foregroundStyle(.secondary).jrbarType(.caption)
                        }
                        .accessibilityElement(children: .combine)
                    }
                }
            }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .onChange(of: row) { old, new in
            if alias == (old.alias ?? "") && !hideAlias { alias = new.alias ?? "" }
            if category == (old.category ?? "") { category = new.category ?? "" }
            if new.history != old.history {
                if new.history.last?.action != "edit" { minutes = "" }
                correcting = false
            }
        }
        .disabled(store.saving || store.report?.enabled != true || store.error != nil)
        .sheet(isPresented: WindowPresenter.presentation($showingLink)) {
            OutcomeLinkChooser(row: row, store: store, hideAlias: hideAlias)
        }
    }

    private func metric(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(value).jrbarType(.headline).monospacedDigit()
            Text(label).foregroundStyle(.secondary).jrbarType(.caption)
        }
        .accessibilityElement(children: .combine)
    }

    private var metadata: [String: JSONValue] {
        var fields: [String: JSONValue] = [:]
        let name = alias.trimmingCharacters(in: .whitespacesAndNewlines)
        if !hideAlias && name != (row.alias ?? "") {
            fields["alias"] = name.isEmpty ? .null : .string(name)
        }
        if category != (row.category ?? "") {
            fields["category"] = category.isEmpty ? .null : .string(category)
        }
        return fields
    }

    private func save(_ action: String) {
        var fields = metadata
        if action != "edit", let value = Int(minutes) { fields["minutes"] = .number(Double(value)) }
        store.decide(row, action: action, fields: fields)
    }
}

private struct OutcomeLinkChooser: View {
    let row: OutcomeRow
    let store: OutcomeStore
    let hideAlias: Bool
    @Environment(\.dismiss) private var dismiss
    @ViewState private var offset = 0
    @ViewState private var report: OutcomeReport?
    @ViewState private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Link to task").jrbarType(.heading)
            if let error { Text(error).foregroundStyle(Tone.failure.color) }
            if let report {
                let targets = report.rows.filter {
                    $0.id != row.id && ["needs_work", "unreviewed"].contains($0.state)
                }
                List(targets) { target in
                    Button {
                        store.decide(row, action: "link", fields: [
                            "target_id": .string(target.id), "target_revision": .number(Double(target.revision))
                        ])
                        dismiss()
                    } label: {
                        VStack(alignment: .leading, spacing: 3) {
                            Text(target.title(hideAlias: hideAlias)).fontWeight(.medium)
                            Text("\(target.stateLabel) · \(report.timestamp(target.latest))")
                                .foregroundStyle(.secondary).jrbarType(.callout)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
                .overlay {
                    if targets.isEmpty {
                        Text("No available task on this page. Reopen accepted work first.").foregroundStyle(.secondary)
                    }
                }
                HStack {
                    Button("Previous") { offset -= OutcomeStore.pageSize }.disabled(offset == 0)
                    Button("Next") { offset += OutcomeStore.pageSize }.disabled(offset + report.rows.count >= report.total)
                    Spacer()
                    Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction)
                }
            } else {
                if error == nil { ProgressView() }
                Spacer()
                Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction)
            }
        }
        .padding(16).frame(width: 420, height: 380)
        .task(id: offset) {
            report = nil
            do {
                let page = try await store.targets(offset: offset)
                if !Task.isCancelled { report = page }
            } catch { if !Task.isCancelled { self.error = error.localizedDescription } }
        }
    }
}
