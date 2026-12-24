import JRBarCore
import JRBarUI
import SwiftUI

extension Notification.Name {
    static let outcomePreferencesChanged = Notification.Name("JRBar.outcomePreferencesChanged")
}

struct OutcomeSettings: View {
    let core: CoreModel
    @ViewState private var settings: OutcomePreferences?
    @ViewState private var deleting = false
    @ViewState private var shortening: Int?
    @ViewState private var busy = false
    @ViewState private var error: String?

    init(core: CoreModel, settings: OutcomePreferences? = nil) {
        self.core = core
        _settings = ViewState(initialValue: settings)
    }

    var body: some View {
        SettingGroup("Outcomes") {
            if !core.connection.isConnected {
                SettingsInformationRow(title: "Track outcomes", subtitle: "The background service is offline.")
            } else if !core.supportsOutcomes {
                SettingsInformationRow(title: "Track outcomes", subtitle: "Update the background service to track outcomes.")
            } else if let settings {
                SettingRow("Track outcomes", subtitle: "List each finished session in History so you can say whether you kept the work. Only providers, times and your answers are saved, on this Mac.") {
                    Toggle("Track outcomes", isOn: Binding(get: { settings.enabled }, set: { send(["enabled": .bool($0)]) }))
                        .labelsHidden().toggleStyle(.switch)
                }
                if settings.enabled {
                    SettingRow("Keep outcomes for") {
                        Picker("Keep outcomes for", selection: Binding(get: { settings.retention_days }, set: { days in
                            if days < settings.retention_days { shortening = days }
                            else { send(["retention_days": .number(Double(days))]) }
                        })) {
                            ForEach([7, 30, 90, 365], id: \.self) { Text("\($0) days").tag($0) }
                        }
                        .labelsHidden().fixedSize()
                    }
                }
                SettingRow("Saved outcomes", subtitle: "Turning tracking off keeps saved answers until they expire.") {
                    Button("Delete all…", role: .destructive) { deleting = true }
                }
            } else if busy {
                ProgressView().controlSize(.small).settingRowStyle()
            }
            if let error {
                SettingRow(error) { Button("Retry") { send([:]) } }
            }
        }
        .disabled(busy)
        .task(id: core.hello) {
            if core.supportsOutcomes { await update([:]) }
        }
        .alert("Delete all outcomes?", isPresented: WindowPresenter.presentation($deleting)) {
            Button("Delete all", role: .destructive) { send(["delete": .bool(true)]) }
            Button("Cancel", role: .cancel) {}
        } message: { Text("This permanently removes every recorded session and your answers. Tracking settings stay the same.") }
        .alert("Shorten retention?", isPresented: WindowPresenter.presentation(Binding(
            get: { shortening != nil }, set: { if !$0 { shortening = nil } })),
               presenting: shortening) { days in
            Button("Keep \(days) days", role: .destructive) { send(["retention_days": .number(Double(days))]) }
            Button("Cancel", role: .cancel) {}
        } message: { days in Text("Sessions older than \(days) days will be permanently deleted.") }
    }

    private func send(_ args: [String: JSONValue]) {
        Task { await update(args) }
    }

    private func update(_ args: [String: JSONValue]) async {
        busy = true
        defer { busy = false }
        do {
            settings = try await core.request("outcomes_configure", args: args, as: OutcomePreferences.self)
            error = nil
            if !args.isEmpty {
                NotificationCenter.default.post(name: .outcomePreferencesChanged, object: core)
            }
        } catch {
            self.error = (error as? CoreReplyError)?.sentence ?? "Couldn’t confirm outcome preferences."
        }
    }
}
