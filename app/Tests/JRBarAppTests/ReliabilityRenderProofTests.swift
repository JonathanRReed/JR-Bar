import JRBarTestSupport
import AppKit
@testable import JRBarCore
import SwiftUI
import Testing
@testable import JRBarApp

/// ImageRenderer produces bitmaps without creating or ordering a window.
@MainActor
@Suite("Reliability render proof", .renderProofAppearance)
struct ReliabilityRenderProofTests {
    @Test(.enabled(if: ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1"))
    func streamDeckConsentAndResetSaveFailure() async throws {
        let core = CoreModel()
        core.handle(.connected)
        core.apply(.state(CoreState(usage: CoreUsage(providers: [CoreProviderUsage(id: "claude", state: "ready")]))))
        core.apply(.settings(CoreSettings(generation: 1, schema: CoreProtocol.knownSettingsSchema,
            document: .object(["serve_enabled": .bool(false), "serve_answer_enabled": .bool(false)]))))
        let settings = SettingsStore(core: core)
        settings.openFolds.insert(SettingsFold.streamDeck)
        let usage = UsageCenterStore(core: core)
        usage.readResetStatus = { _ in CoreReply(id: "fixture", ok: true, result: .object([
            "persistence": .object(["dirty": .bool(true), "error": .string("refused_full")])])) }
        await usage.loadResetStatus().value
        for dark in [false, true] {
            let content = VStack(spacing: 20) {
                StreamDeckCard(store: settings)
                if usage.resetSaveFailure != nil { ResetSaveNotice {} }
            }
            .padding(24)
            .environment(settings)
            // A window capture: ImageRenderer cannot draw native switches.
            try await U5Proof.render(content, name: "consent-and-reset-save", width: 760, dark: dark)
        }
    }
}
