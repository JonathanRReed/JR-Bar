import JRBarTestSupport
import Foundation
import Testing
@testable import JRBarCore

/// The shared connect step for the mock-core round-trip suites.
enum MockEffectsRoundTripTests {
    @MainActor
    static func connectedModel(socket: String) async throws -> CoreModel {
        #expect(await MockCoreIntegrationTests.waitForSocket(socket), "the mock should create its socket")
        let model = CoreModel(socketPath: socket)
        model.start()
        let populated = await MockCoreIntegrationTests.wait { model.hello != nil && model.state != nil }
        #expect(populated, "hello and state should arrive")
        return model
    }
}
