import Foundation
import JRBarTestSupport
import Observation
import Testing
@testable import JRBarCore

/// Launches `scripts/mock-core.py --once` on a temporary socket, connects the
/// real client, and checks the observable model fills in.
@Suite("Mock core integration", .serialized, .hangGuard)
struct MockCoreIntegrationTests {
    static var scriptURL: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()   // JRBarCoreTests
            .deletingLastPathComponent()   // Tests
            .deletingLastPathComponent()   // app
            .appending(path: "scripts/mock-core.py")
    }

    /// AF_UNIX paths are capped at 104 bytes, so the socket lives in the
    /// per-user temporary directory rather than a deep scratch path.
    static func temporarySocketPath() -> String {
        let name = "jrbar-test-\(UUID().uuidString.prefix(8)).sock"
        return (NSTemporaryDirectory() as NSString).appendingPathComponent(name)
    }

    /// The mock watches this test process, so a killed run leaves none behind.
    static func launchMock(socket: String, extraArguments: [String] = ["--once"]) throws -> Process {
        let process = Process()
        let python = MockCorePython.command(appDirectory: scriptURL.deletingLastPathComponent().deletingLastPathComponent())
        process.executableURL = python.executable
        let watch = ["--parent-pid", "\(ProcessInfo.processInfo.processIdentifier)"]
        process.arguments = python.leading + [scriptURL.path, "--socket", socket] + watch + extraArguments
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.standardError
        try process.run()
        return process
    }

    static func waitForSocket(_ path: String) async -> Bool {
        while !FileManager.default.fileExists(atPath: path), !Task.isCancelled { await Task.yield() }
        return FileManager.default.fileExists(atPath: path)
    }

    /// Giving up takes one more poll past the deadline: the model's
    /// updates land on the main actor, and a main thread held longer than
    /// the deadline wakes this poll ahead of the update that arrived
    /// meanwhile. The last sleep queues behind it.
    @MainActor
    static func wait(until condition: @MainActor () -> Bool) async -> Bool {
        await waitForObservedState(condition)
    }

    /// What the client handed the model, in order — the four documents
    /// outlive the socket here, where the model rightly lets them go.
    @MainActor
    @Observable final class FrameLog {
        var messages: [CoreMessage] = []

        var hello: CoreHello? {
            for case .hello(let value) in messages { return value }
            return nil
        }

        var state: CoreState? {
            for case .state(let value) in messages { return value }
            return nil
        }

        var lights: CoreLights? {
            for case .lights(let value) in messages { return value }
            return nil
        }

        var settings: CoreSettings? {
            for case .settings(let value) in messages { return value }
            return nil
        }
    }

    @Test("the model populates from a --once mock, then notices the disconnect")
    @MainActor
    func populatesFromMock() async throws {
        #expect(FileManager.default.fileExists(atPath: Self.scriptURL.path), "mock-core.py is next to the package")
        let socket = Self.temporarySocketPath()
        let mock = try Self.launchMock(socket: socket)
        defer {
            if mock.isRunning { mock.terminate() }
            try? FileManager.default.removeItem(atPath: socket)
        }
        #expect(await Self.waitForSocket(socket), "the mock should create its socket")

        // The model's own client, with every frame noted on its way in:
        // --once drops the socket straight after the four documents, and
        // a dropped socket clears the facts it carried.
        let model = CoreModel(socketPath: socket)
        let frames = FrameLog()
        var events: [CoreEvent] = []
        model.onEvent = { events.append($0) }
        let client = CoreClient(socketPath: socket) { event in
            Task { @MainActor in
                if case .message(let message) = event { frames.messages.append(message) }
                model.handle(event)
            }
        }
        client.start()
        defer { client.stop() }

        let populated = await Self.wait {
            frames.hello != nil && frames.state != nil && frames.lights != nil && frames.settings != nil
        }
        #expect(populated, "hello, state, lights and settings should all arrive")

        #expect(events.isEmpty)
        #expect(model.lastDecodeFailure == nil)

        // --once closes the socket after the four documents: the client must
        // report that and go back to reconnecting, and the model must drop
        // the facts the closed socket carried — the next daemon's are its
        // own — while the settings document and the hello stay.
        let dropped = await Self.wait {
            if case .disconnected = model.connection { return true }
            if case .connecting = model.connection { return true }
            return false
        }
        #expect(dropped, "the client should notice the socket closing")
        #expect(model.state == nil)
        #expect(model.lights == nil)
        #expect(model.settings?.schema == 3)
        #expect(model.hello?.coreVersion == "0.8.0-mock")
        #expect(model.isLive == false)
        mock.waitUntilExit()
        #expect(mock.terminationStatus == 0)
    }

    @Test("commands round-trip against the timeline mock")
    @MainActor
    func commandsRoundTrip() async throws {
        let socket = Self.temporarySocketPath()
        let mock = try Self.launchMock(socket: socket, extraArguments: ["--step", "60"])
        defer {
            mock.terminate()
            mock.waitUntilExit()
            try? FileManager.default.removeItem(atPath: socket)
        }
        #expect(await Self.waitForSocket(socket))

        let model = CoreModel(socketPath: socket)
        model.start()
        defer { model.stop() }
        #expect(await Self.wait { model.isLive && model.lights != nil })

        // A command's in-flight count moves twice per send; no reader is
        // woken by it (a view re-rendered per command used to).
        final class Tripped: @unchecked Sendable { var fired = false }
        let inFlightRead = Tripped()
        withObservationTracking { _ = model.inFlightCommands } onChange: { inFlightRead.fired = true }
        let reply = try await model.send("set_brightness", args: ["device": "all", "value": 0.5])
        #expect(reply.ok)
        #expect(reply.result?["value"]?.doubleValue == 0.5)
        #expect(model.inFlightCommands == 0)
        #expect(!inFlightRead.fired)

        let missing = try await model.send("open_session", args: ["session": "nope"])
        #expect(!missing.ok)
        #expect(missing.error?.code == "not_found")

        // A forgotten send the daemon refuses still leaves a line.
        model.post("open_session", args: ["session": "nope"])
        #expect(await Self.wait { model.lastDecodeFailure?.hasPrefix("open_session") == true })
        #expect(model.logTail.contains { $0.message?.hasPrefix("open_session refused") == true && $0.level == "warn" })

        // The brightness write is reflected in the next state document.
        #expect(await Self.wait {
            model.devices.first { $0.kind == "pro" }?.brightnessFraction == 0.5
        })

        // The timeline's first step (Claude working) is in flight; the ask
        // opens after 1.5 steps, so with --step 60 it is not here yet.
        #expect(model.openAsks.isEmpty)
    }
}
