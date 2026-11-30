import JRBarTestSupport
import AppKit
import Foundation
import SwiftUI
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// A Usage Center card whose Claude reading was kept through failed polls:
/// beside its Stale badge it says how old the numbers are ("read 5h 10m ago",
/// counted from `read_at`), not how long ago the last failed attempt was.
/// Off by default; set `JRBAR_RENDER_PROOF=1` to write PNGs into
/// `JRBAR_RENDER_PROOF_DIR`, using the mock daemon's `stale` usage scenario.
@Suite("Usage stale reading render proof", .serialized, .renderProofAppearance, .hangGuard)
@MainActor
struct UsageStaleRenderProofTests {
    init() throws { try U5Proof.pinDefaultAccent() }
    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func staleReadingNamesItsAge() async throws {
        let (core, process) = try await WindowsRenderProofTests.mock(startAt: 6, extra: ["--usage-scenario", "stale"])
        defer { process.terminate(); core.stop() }
        let store = UsageCenterStore(core: core)
        store.windowDidOpen()
        try await WindowsRenderProofTests.settle {
            !store.providers.isEmpty && store.providers.allSatisfy { store.history(for: $0) != nil }
        }
        let claude = try #require(store.providers.first { $0.id == "claude" })
        let codex = try #require(store.providers.first { $0.id == "codex" })
        let codexRead = try #require(codex.readingAt)
        store.now = Date(timeIntervalSince1970: codexRead + 60)
        #expect(claude.isStale)
        let read = try #require(claude.readAt)
        let observed = try #require(claude.observedAt)
        #expect(observed - read > 5 * 3600, "the numbers are hours older than the last attempt")
        let stale = UsageCardCopy.readingAgeText(claude, now: store.now)
        // A standalone line is capitalised; the case is the row's business.
        #expect(stale?.lowercased().hasPrefix("read 5h") == true, "\(stale ?? "nil")")
        #expect(UsageCardCopy.readingAgeText(codex, now: store.now)?.lowercased() == "read 1m ago")
        let savedSelection = UserDefaults.standard.object(forKey: "usageCenter.provider")
        defer {
            if let savedSelection { UserDefaults.standard.set(savedSelection, forKey: "usageCenter.provider") }
            else { UserDefaults.standard.removeObject(forKey: "usageCenter.provider") }
        }
        UserDefaults.standard.set(claude.identity, forKey: "usageCenter.provider")
        try WindowsRenderProofTests.write("usage-center-stale", size: CGSize(width: 1000, height: 1340)) {
            UsageCenterView(store: store).tint(.blue).accentColor(.blue)
        }
        store.windowDidClose()
    }
}
