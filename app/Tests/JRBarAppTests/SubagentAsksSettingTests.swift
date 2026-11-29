import Foundation
import JRBarCore
import Testing
@testable import JRBarApp

/// The Agents page's "Alert me for sub-agent asks" switch: its words match what the
/// daemon does with a worker's ask, and it still writes the one key the
/// daemon reads.
@Suite struct SubagentAsksSettingTests {
    private var appSources: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appending(path: "Sources/JRBarApp")
    }

    private func pageSource() throws -> String {
        try String(contentsOf: appSources.appending(path: "SettingsAgentsPage.swift"), encoding: .utf8)
    }

    @Test func thePageStillBindsTheDaemonsKey() throws {
        let key = SettingsKey.all.first { $0.path == "subagent_asks_alert" }
        #expect(key?.page == .agents)
        #expect(key?.kind == .bool)
        let source = try pageSource()
        #expect(SettingsFormRows.alertMeForSubAgentAsks.path == "subagent_asks_alert")
        #expect(source.contains("path: SettingsFormRows.alertMeForSubAgentAsks.path"))
    }

    @Test func thePageAndTheSearchIndexShareThoseWords() throws {
        let source = try pageSource()
        #expect(source.contains("subtitle: SubagentAsksCopy.subtitle"))
        #expect(!source.contains("Sub-agents cannot be answered"))
        let row = SettingsSearch.rows.first { $0.title == "Alert me for sub-agent asks" }
        #expect(row?.subtitle == SubagentAsksCopy.subtitle)
        #expect(row?.chapter == .agents)
    }
}
