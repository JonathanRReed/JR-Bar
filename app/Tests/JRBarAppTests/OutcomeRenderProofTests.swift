import AppKit
import JRBarCore
import JRBarTestSupport
import SwiftUI
import Testing
@testable import JRBarApp

@Suite("Outcome views", .serialized, .renderProofAppearance, .hangGuard)
@MainActor
struct OutcomeRenderProofTests {
    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func reviewAndReport() throws {
        let folder = SettingsRenderProofTests.directory
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        for review in [true, false] {
            let model = OutcomeStore(core: CoreModel(socketPath: NSTemporaryDirectory() + "unused-outcome-proof.sock"))
            model.review = review
            model.report = try OutcomeExample.sample(queue: review)
            model.selection = model.report?.rows.first?.id
            let content = OutcomeContent(store: model, review: review, hideAlias: false)
                .background(Color(nsColor: .windowBackgroundColor))
            for dark in [false, true] {
                let size = CGSize(width: 730, height: review ? 460 : 590)
                let rep = try SettingsRenderProofTests.snapshot(content, size: size, dark: dark)
                let image = try #require(SettingsRenderProofTests.cropped(rep))
                let png = try #require(NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]))
                let name = "outcomes-\(review ? "review" : "report")-\(dark ? "dark" : "light").png"
                try png.write(to: folder.appendingPathComponent(name))
            }
        }
    }
}
