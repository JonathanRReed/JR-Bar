import AppKit
import JRBarTestSupport
import Testing
import SwiftUI
@testable import JRBarApp

@MainActor
@Suite("Shelf external file render proofs", .temporaryDirectory, .serialized, .renderProofAppearance)
struct ExternalFileActionRenderProofTests {
    @Test(.enabled(if: ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1",
                   "set JRBAR_RENDER_PROOF=1 for Shelf proofs"))
    func shelfFileProofs() async throws {
        let root = TestTemporaryDirectory.currentURL.appendingPathComponent(UUID().uuidString)
        let folder = root.appendingPathComponent("Files")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let suite = "jrbar-file-proof-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let metadata = ExternalFileMetadata()
        let tray = ShelfTrayModel(defaults: defaults, metadata: metadata)
        tray.loadThumbnail = { _, done in done(nil) }
        tray.add([folder])
        await tray.refreshMetadata()
        _ = await metadata.resolveIcon(folder)
        let timers = ShelfTimerModel(storeURL: root.appendingPathComponent("timers.json"), schedulingEnabled: false)
        let model = NotchCardModel(timers: timers, tray: tray, runtimeEnabled: false)
        model.show(.shelf)
        let card = NotchCardView(model: model, style: .glass, width: 480, pinnedLayout: true)
            .background(Color(nsColor: .windowBackgroundColor))
        for dark in [false, true] {
            try ProofRender.write(card, size: CGSize(width: 480, height: 300),
                                  name: "shelf-folder-\(dark ? "dark" : "light")", dark: dark)
        }
        try FileManager.default.removeItem(at: folder)
        _ = await tray.presentURLs(of: tray.entries)
        for dark in [false, true] {
            try ProofRender.write(card, size: CGSize(width: 480, height: 300),
                                  name: "shelf-deleted-\(dark ? "dark" : "light")", dark: dark)
        }
    }
}
