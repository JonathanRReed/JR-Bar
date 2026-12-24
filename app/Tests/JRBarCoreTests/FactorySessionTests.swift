import Foundation
import JRBarTestSupport
import Testing
@testable import JRBarCore

@Suite("Factory browser-session commands", .serialized, .hangGuard)
struct FactorySessionTests {
    @MainActor
    @Test("browser connection commands preserve profile, confirmation and selected account across the socket")
    func roundTrip() async throws {
        let socket = MockCoreIntegrationTests.temporarySocketPath()
        let mock = try MockCoreIntegrationTests.launchMock(socket: socket, extraArguments: ["--step", "86400"])
        defer {
            if mock.isRunning { mock.terminate() }
            try? FileManager.default.removeItem(atPath: socket)
        }
        let core = try await MockEffectsRoundTripTests.connectedModel(socket: socket)
        defer { core.stop() }
        let profiles = try await core.factorySessionProfiles()
        let selected = try #require(profiles.first)
        _ = try await core.importFactorySession(selected, instance: "work")
        _ = try await core.disconnectFactorySession(instance: "work")
        do {
            _ = try await core.importFactorySession(selected, instance: "wrong-reply")
            Issue.record("a reply naming another account was accepted")
        } catch { #expect((error as? CoreReplyError)?.code == "bad_reply") }
        let devinProfiles = try await core.devinSessionProfiles()
        let devinProfile = try #require(devinProfiles.first)
        _ = try await core.importDevinSession(devinProfile, instance: "work")
        do {
            _ = try await core.importDevinSession(devinProfile, instance: "wrong-reply")
            Issue.record("a Devin import for another account was accepted")
        } catch { #expect((error as? CoreReplyError)?.code == "bad_reply") }
    }

    @MainActor
    @Test("offline browser operations fail without claiming a connection")
    func offline() async {
        let core = CoreModel()
        await #expect(throws: CoreClientError.notConnected) { try await core.factorySessionProfiles() }
    }
}
