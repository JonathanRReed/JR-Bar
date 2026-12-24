import AppKit
@testable import JRBarCore
import JRBarTestSupport
import SwiftUI
import Testing
@testable import JRBarApp

@Suite("Outcome views", .serialized, .renderProofAppearance, .hangGuard)
@MainActor
struct OutcomeRenderProofTests {
    private func store(_ review: OutcomeReview? = nil, all: Bool = false) -> OutcomeStore {
        let core = CoreModel(socketPath: NSTemporaryDirectory() + "unused-outcome-proof.sock")
        core.handle(.connected)
        core.apply(.hello(CoreHello(capabilities: ["outcomes"])))
        core.apply(.state(CoreState(sessions: [CoreSession(id: "live-0", provider: "claude")])))
        let store = OutcomeStore(core: core)
        store.review = review
        store.all = all
        store.selection = review?.rows.first?.id
        return store
    }

    private func save(_ view: some View, _ name: String, height: CGFloat, width: CGFloat = 730) throws {
        let folder = SettingsRenderProofTests.directory
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let page = view.jrbarType(.body).background(Color(nsColor: .windowBackgroundColor))
        for dark in [false, true] {
            let rep = try SettingsRenderProofTests.snapshot(page, size: CGSize(width: width, height: height), dark: dark)
            let png = try #require(rep.representation(using: .png, properties: [:]))
            try png.write(to: folder.appendingPathComponent("outcomes-\(name)-\(dark ? "dark" : "light").png"))
        }
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func reviewAndReport() throws {
        try save(OutcomeReviewPage(store: store(OutcomeExample.review())), "review", height: 660)
        try save(OutcomeReviewPage(store: store(OutcomeExample.review(answered: true), all: true)), "all", height: 660)
        try save(OutcomeReviewPage(store: store(OutcomeExample.review())), "review-narrow", height: 400, width: 560)
        try save(OutcomeReviewPage(store: store(OutcomeExample.review(0))), "review-empty", height: 360)
        let report = store()
        report.report = try OutcomeExample.report()
        try save(OutcomeReportPage(store: report), "report", height: 330)
        for enabled in [true, false] {
            let settings = OutcomePreferences(enabled: enabled, retention_days: 30)
            let rows = OutcomeSettings(core: store().core, settings: settings).padding(20)
            try save(rows, enabled ? "settings" : "settings-off", height: enabled ? 260 : 220, width: 640)
        }
    }
}
