import JRBarTestSupport
import AppKit
import Foundation
import SwiftUI
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// Invented projects and numbers.
enum UsageProjectsFixture {
    static func row(_ name: String?, _ tokens: Int, _ cost: Double, share: Double?, agents: Int,
                    estimated: Int = 0, unpriced: Int = 0) -> UsageReport.Row {
        UsageReport.Row(name: name, tokens: tokens, costUsd: cost, costSharePct: share,
                        estimatedTokens: estimated, unpricedTokens: unpriced, agents: agents)
    }

    static let report = UsageReport(
        pricesAsOf: "2026-12-23",
        rows: [
            row("parser", 912_400_000, 1284.2, share: 71.3, agents: 214, estimated: 8_000_000),
            row("work/website", 201_000_000, 402.77, share: 22.4, agents: 63),
            row("clients/website", 38_600_000, 96.4, share: 5.4, agents: 12),
            row("a-folder-with-a-very-long-name-that-has-to-be-shortened-in-the-middle-of-the-row", 4_100_000, 7.85, share: 0.4, agents: 3),
            row("field-notes", 52_000, 0, share: 0, agents: 1, unpriced: 52_000),
            row(nil, 3_300_000, 9.1, share: 0.5, agents: 8),
        ],
        total: row(nil, 1_159_452_000, 1800.32, share: nil, agents: 301, estimated: 8_000_000, unpriced: 52_000),
        readingFiles: 0, unreadFiles: 0, unreadProviders: [])
}

@Suite("Usage Center projects")
@MainActor
struct UsageProjectsTests {
    @Test func theReplyDecodesWithAnUnknownProjectAndNoShare() throws {
        let json = """
        {"version":1,"from":"2026-12-01","to":"2026-12-07","timezone":"CET","by":"project","prices_as_of":"2026-12-23",
         "rows":[{"name":null,"tokens":42,"tokens_in":40,"tokens_out":2,"cache_read":0,"cost_usd":0,"cost_share_pct":null,
                  "estimated_tokens":0,"unpriced_tokens":42,"agents":1}],
         "total":{"tokens":42,"tokens_in":40,"tokens_out":2,"cache_read":0,"cost_usd":0.0,"estimated_tokens":0,
                  "unpriced_tokens":42,"agents":1},
         "estimated_models":[],"unpriced_models":["mystery"],"reading_files":3,"unread_files":1,"unread_providers":["pi"]}
        """
        let report = try JSONDecoder().decode(UsageReport.self, from: Data(json.utf8))
        let row = try #require(report.rows.first)
        #expect(row.name == nil && row.agents == 1)
        #expect(UsageProjectsTable.costLabel(row) == "No price")
        #expect(UsageProjectsTable.shareLabel(row) == "")
        #expect(UsageProjectsTable.notes(report, showCost: false) == [
            "Still reading local history. These are the records read so far.",
            "1 transcript could not be read.",
            "No history could be read for Pi.",
        ])
    }

    @Test func theNotesDateThePricesAndNameWhatIsGuessed() {
        let report = UsageProjectsFixture.report
        #expect(UsageProjectsTable.notes(report, showCost: true) == [
            "Costs are list-price estimates, not a bill. Prices are from 2026-12-23.",
            "8.0M tokens use a stand-in price. Each provider's page says which.",
            "52k tokens have no price and add no cost.",
        ])
        #expect(report.rows.map(UsageProjectsTable.shareLabel) == ["71%", "22%", "5%", "<1%", "", "<1%"])
    }

    @Test func aRangeIncludesToday() throws {
        let zone = try #require(TimeZone(identifier: "Europe/Berlin"))
        // 00:30 on 1 March 2027 in Berlin, still February in UTC.
        let now = Date(timeIntervalSince1970: 1_803_857_400)
        let week = UsageReport.days(.week, endingOn: now, timeZone: zone)
        #expect(week.from == "2027-02-23")
        #expect(week.to == "2027-03-01")
    }
}

@Suite("Usage projects render proof", .serialized, .renderProofAppearance)
@MainActor
struct UsageProjectsRenderProofTests {
    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func projectsTable() throws {
        for showCost in [true, false] {
            let name = showCost ? "usage-projects" : "usage-projects-no-cost"
            try WindowsRenderProofTests.write(name, size: CGSize(width: 780, height: 470)) {
                UsageProjectsTable(report: UsageProjectsFixture.report, showCost: showCost).padding(24)
            }
        }
    }
}
