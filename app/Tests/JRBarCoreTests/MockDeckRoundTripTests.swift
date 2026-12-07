import Foundation
import JRBarTestSupport
import Testing
@testable import JRBarCore

@Suite("Mock deck round trips", .serialized, .hangGuard)
struct MockDeckRoundTripTests {
    @Test("--deck recovering refuses Apply until Restore succeeds")
    @MainActor
    func recovering() async throws {
        let socket = MockCoreIntegrationTests.temporarySocketPath()
        let mock = try MockCoreIntegrationTests.launchMock(socket: socket, extraArguments: ["--step", "600", "--deck", "recovering"])
        defer {
            if mock.isRunning { mock.terminate() }
            try? FileManager.default.removeItem(atPath: socket)
        }
        let model = try await MockEffectsRoundTripTests.connectedModel(socket: socket)
        defer { model.stop() }
        #expect(model.deck?.keymap.needsRecovery == true)
        #expect(model.deck?.device?.receipt?.code == "recovery_required")
        let apply = try await model.deckApplyKeymap(profile: 0, layer: 0, includeAuxiliary: false)
        #expect(!apply.ok && apply.error?.code == "recovery_required")
        #expect(apply.error?.message == "A transfer was interrupted. Backup retained. Choose Restore device keymap, not Apply again.")
        let restore = try await model.deckRestoreKeymap()
        #expect(restore.ok && restore.result?["code"]?.stringValue == "keymap_restored")
        #expect(await MockCoreIntegrationTests.wait { model.deck?.keymap.state == .stock })
        let applyNow = try await model.deckApplyKeymap(profile: 0, layer: 1, includeAuxiliary: true)
        #expect(applyNow.ok && applyNow.result?["code"]?.stringValue == "keymap_verified")
        #expect(applyNow.result?["changes"]?.arrayValue?.count == 20)
    }
}
