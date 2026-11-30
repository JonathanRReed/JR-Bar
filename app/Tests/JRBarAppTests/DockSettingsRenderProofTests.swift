import AppKit
import JRBarCore
import JRBarTestSupport
import JRBarUI
import SwiftUI
import Testing

@testable import JRBarApp

@Suite("Dock settings proofs", .serialized, .temporaryDirectory, .renderProofAppearance)
@MainActor
struct DockSettingsRenderProofTests {
    @Test(.enabled(if: SettingsRenderProofTests.enabled))
    func page() async throws {
        let fixture = try SettingsRenderProofTests.fixture()
        defer { fixture.toys.shutdown() }
        let sizes: [(name: String, width: CGFloat, height: CGFloat)] = [
            ("default", 650, 550), ("minimum", 530, 360),
        ]
        fixture.settings.openFeature("dock")
        for size in sizes {
            for dark in [false, true] {
                let page = SettingsSheetContent(store: fixture.settings, sheet: .feature("dock"))
                    .environment(\.renderSnapshot, true).jrbarAccessibility(reduceMotion: true)
                let bitmap = try SettingsRenderProofTests.snapshot(
                    page, size: CGSize(width: size.width, height: size.height), dark: dark)
                let png = try #require(bitmap.representation(using: .png, properties: [:]))
                let directory = SettingsRenderProofTests.directory
                try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
                let name = "dock-\(size.name)-viewport-\(dark ? "dark" : "light").png"
                try png.write(to: directory.appendingPathComponent(name))
                fixture.settings.openFolds.insert(SettingsFeatureOptions.fold("dock"))
                for section in SettingsFeatureOptions.sectionTitles["dock"] ?? [] {
                    fixture.settings.setFold(SettingsFeatureOptions.section("dock", section), open: true)
                }
                let full = VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
                    SettingsFeatureDetail(toy: fixture.utilities.dock, expandDisclosures: true)
                }.padding(JRBarTokens.Space.xl).environment(fixture.settings)
                try await U5Proof.render(full, name: "dock-\(size.name)-full", width: size.width, dark: dark)
                fixture.settings.openFolds.remove(SettingsFeatureOptions.fold("dock"))
            }
        }
        var draft = DockSettings(enabled: true)
        draft.enhance.musicFullControls = true
        let optedIn = draft
        fixture.utilities.dock.settings = { optedIn }
        for dark in [false, true] {
            let content = VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
                SettingsFeatureDetail(toy: fixture.utilities.dock)
            }.padding(JRBarTokens.Space.xl).environment(fixture.settings)
            try await U5Proof.render(content, name: "dock-permissions-minimum", width: 530, dark: dark)
            for size in DockPreviewSize.allCases {
                try await U5Proof.render(
                    DockSettingsWidgetSample(size: size).padding(JRBarTokens.Space.md),
                    name: "dock-widget-\(size.rawValue)", width: 366, dark: dark)
            }
        }
    }
}
