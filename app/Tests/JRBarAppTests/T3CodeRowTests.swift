import JRBarTestSupport
import Foundation
import Testing
import JRBarCore
@testable import JRBarApp

@Suite(.renderProofAppearance) struct T3CodeRowTests {
    @Test("automatic detection ignores the legacy switch")
    func automaticDetection() throws {
        for enabled in [false, true] {
            let json = try JSONDecoder().decode(JSONValue.self, from: Data(
                "{\"present\":true,\"enabled\":\(enabled),\"running\":true}".utf8))
            let status = try #require(T3CodeStatus.parse(json))
            #expect(status.line == "Running")
            #expect(status.isSettling)
            var stopped = status
            stopped.running = false
            #expect(stopped.line == "Not running")
            #expect(!stopped.isSettling)
        }
        #expect(T3CodeStatus.parse(nil) == nil)
    }
}

@Suite("T3 installation visibility", .renderProofAppearance)
struct T3CodeInstallationTests {
    @Test("installation status distinguishes an absent app from a stopped install")
    func installationStatus() throws {
        for (document, installed) in [
            (#"{"present":false,"enabled":false,"running":false,"installed":false}"#, false),
            (#"{"present":false,"enabled":false,"running":false,"installed":true}"#, true),
            (#"{"present":true,"enabled":false,"running":false}"#, true),
            (#"{"present":false,"enabled":false,"running":true}"#, true),
            (#"{"present":false,"enabled":false}"#, false),
        ] {
            let json = try JSONDecoder().decode(JSONValue.self, from: Data(document.utf8))
            let status = try #require(T3CodeStatus.parse(json))
            #expect(status.installed == installed)
        }
    }
}
