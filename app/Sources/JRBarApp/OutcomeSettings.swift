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

    var body: some View {
        SettingGroup("Outcomes") {
            if !core.connection.isConnected {
                SettingsInformationRow(title: "Track outcomes", subtitle: "The background service is offline.")
            } else if !core.supportsOutcomes {
                SettingsInformationRow(title: "Track outcomes", subtitle: "Update the background service to track outcomes.")
            } else if let settings {
                SettingRow("Track outcomes", subtitle: "Each finished turn starts a task unless it belongs to a retry. Save providers, times and reviews on this Mac. No prompts or transcripts.") {
                    Toggle("Track outcomes", isOn: Binding(get: { settings.enabled }, set: { send(["enabled": .bool($0)]) }))
                        .labelsHidden().toggleStyle(.switch)
                }
                if settings.enabled {
                    SettingRow("Keep tasks for", subtitle: settings.retention_days == 7 ? "Seven days is too short to measure reopening." : nil) {
                        Picker("Keep tasks for", selection: Binding(get: { settings.retention_days }, set: { days in
                            if days < settings.retention_days { shortening = days }
                            else { send(["retention_days": .number(Double(days))]) }
                        })) {
                            ForEach([7, 30, 90, 365], id: \.self) { Text("\($0) days").tag($0) }
                        }
                        .labelsHidden().fixedSize()
                    }
                    SettingRow("Report time zone") {
                        Picker("Report time zone", selection: Binding(get: { settings.timezone }, set: { send(["timezone": .string($0)]) })) {
                            Text("Follow this Mac").tag("local")
                            Text("UTC").tag("UTC")
                            ForEach(TimeZone.knownTimeZoneIdentifiers.filter { $0 != "UTC" }, id: \.self) {
                                Text($0.replacingOccurrences(of: "_", with: " ")).tag($0)
                            }
                        }.labelsHidden().frame(maxWidth: 220)
                    }
                }
                SettingRow("Saved outcomes", subtitle: "Turning tracking off keeps existing reviews until they expire.") {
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
        } message: { Text("This permanently removes tasks, aliases and review history. Tracking settings stay the same.") }
        .alert("Shorten retention?", isPresented: WindowPresenter.presentation(Binding(
            get: { shortening != nil }, set: { if !$0 { shortening = nil } })),
               presenting: shortening) { days in
            Button("Keep \(days) days", role: .destructive) { send(["retention_days": .number(Double(days))]) }
            Button("Cancel", role: .cancel) {}
        } message: { days in Text("Tasks outside the last \(days) days will be permanently deleted.") }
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
