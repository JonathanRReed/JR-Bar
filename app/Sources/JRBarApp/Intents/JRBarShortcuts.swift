#if canImport(AppIntents)
import AppIntents
import Foundation
import JRBarCore

@available(macOS 26.0, *)
private struct ShortcutRefusal: LocalizedError {
    let line: String
    var errorDescription: String? { line }
}

@available(macOS 26.0, *)
enum JRBarShortcut {
    static func seconds(for minutes: Int) throws -> Int {
        guard (1...(AppCommand.maximumSeconds / 60)).contains(minutes) else {
            throw ShortcutRefusal(line: "Choose a duration between 1 minute and 24 hours.")
        }
        return minutes * 60
    }

    @MainActor static func run(_ command: AppCommand, on router: AppCommandRouter? = nil) async throws {
        if case .refused(let line) = await (router ?? .shared).perform(command) {
            throw ShortcutRefusal(line: line)
        }
    }

    static func waitingSummary(_ names: [String]) -> String {
        if names.isEmpty { return "No agents need you." }
        let list = names.formatted(.list(type: .and))
        return names.count == 1 ? "1 agent needs you: \(list)." : "\(names.count) agents need you: \(list)."
    }
}

@available(macOS 26.0, *)
struct AgentsNeedingMeIntent: AppIntent {
    static let title: LocalizedStringResource = "Agents needing me"

    @MainActor func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        guard let names = AppCommandRouter.shared.waitingAgentNames?() else {
            throw ShortcutRefusal(line: MonitorWords.sentence)
        }
        let summary = JRBarShortcut.waitingSummary(names)
        return .result(value: summary, dialog: "\(summary)")
    }
}

@available(macOS 26.0, *)
struct OpenNextAskIntent: AppIntent {
    static let title: LocalizedStringResource = "Open the next ask"
    static let openAppWhenRun = true

    @MainActor func perform() async throws -> some IntentResult {
        try await JRBarShortcut.run(.revealAsk)
        return .result()
    }
}

@available(macOS 26.0, *)
struct KeepAwakeIntent: AppIntent {
    static let title: LocalizedStringResource = "Keep awake"
    @Parameter(title: "Minutes", default: 30) var minutes: Int

    static var parameterSummary: some ParameterSummary {
        Summary("Keep awake for \(\.$minutes) minutes")
    }

    @MainActor func perform() async throws -> some IntentResult {
        try await JRBarShortcut.run(.keepAwake(seconds: JRBarShortcut.seconds(for: minutes)))
        return .result()
    }
}

@available(macOS 26.0, *)
struct QuietIntent: AppIntent {
    static let title: LocalizedStringResource = "Quiet"
    @Parameter(title: "Minutes", default: 30) var minutes: Int

    static var parameterSummary: some ParameterSummary {
        Summary("Quiet for \(\.$minutes) minutes")
    }

    @MainActor func perform() async throws -> some IntentResult {
        try await JRBarShortcut.run(.quiet(mode: nil, seconds: JRBarShortcut.seconds(for: minutes)))
        return .result()
    }
}

@available(macOS 26.0, *)
struct OpenJRBarPanelIntent: AppIntent {
    static let title: LocalizedStringResource = "Open JR-Bar panel"
    static let openAppWhenRun = true

    @MainActor func perform() async throws -> some IntentResult {
        try await JRBarShortcut.run(.panel(toggle: false))
        return .result()
    }
}

@available(macOS 26.0, *)
struct JRBarShortcuts: AppShortcutsProvider {
    static func registerIfPackaged(resources: URL? = Bundle.main.resourceURL) {
        guard let metadata = resources?.appendingPathComponent("Metadata.appintents/extract.actionsdata"),
              FileManager.default.isReadableFile(atPath: metadata.path) else { return }
        updateAppShortcutParameters()
    }

    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: AgentsNeedingMeIntent(), phrases: ["Who needs me in \(.applicationName)"],
                    shortTitle: "Agents needing me", systemImageName: "person.crop.circle.badge.exclamationmark")
        AppShortcut(intent: OpenNextAskIntent(), phrases: ["Open the next ask in \(.applicationName)", "Answer the next ask in \(.applicationName)"],
                    shortTitle: "Open the next ask", systemImageName: "questionmark.bubble")
        AppShortcut(intent: KeepAwakeIntent(), phrases: ["Keep me awake with \(.applicationName)"],
                    shortTitle: "Keep awake", systemImageName: "cup.and.saucer")
        AppShortcut(intent: QuietIntent(), phrases: ["Quiet \(.applicationName)"],
                    shortTitle: "Quiet", systemImageName: "moon")
        AppShortcut(intent: OpenJRBarPanelIntent(), phrases: ["Open the \(.applicationName) panel"],
                    shortTitle: "Open panel", systemImageName: "macwindow")
    }
}
#endif
