import JRBarTestSupport
import Synchronization
import Testing
@testable import JRBarCore

extension CoreClientTests {
    @Test("an incompatible state frame closes the subscription for a new full state", .hangGuard,
          arguments: ["state", "state_delta"])
    func incompatibleStateRetiresConnection(_ type: String) async throws {
        let stub = ReplayStubCore(path: Self.temporarySocketPath())
        stub.hellos = [
            #"{"t":"hello","v":1,"capabilities":["state_slices"]}"#,
            #"{"t":"hello","v":1,"capabilities":[]}"#,
        ]
        stub.pushes = [[
            #"{"t":"state","v":1,"generation":10}"#,
            #"{"t":"synthetic_additive_kind","v":2}"#,
            #"{"t":"\#(type)","v":2,"generation":11,"base_generation":10,"slices":{}}"#,
            #"{"t":"log","v":1,"message":"past-incompatible-state"}"#,
        ], [
            #"{"t":"state","v":1,"generation":20}"#,
        ]]
        try stub.start()
        defer { stub.stop() }

        let outcome = TestSignal()
        let recovered = TestSignal()
        let firstOutcome = Mutex<Bool?>(nil)
        let sawAdditiveKind = Mutex(false)
        let client = CoreClient(socketPath: stub.path, idleProbeInterval: 3_600) { event in
            switch event {
            case .message(.unknown(let kind, _)) where kind == "synthetic_additive_kind":
                sawAdditiveKind.withLock { $0 = true }
            case .disconnected:
                firstOutcome.withLock { if $0 == nil { $0 = true } }
                outcome.signal()
            case .message(.log(let log)) where log.message == "past-incompatible-state":
                firstOutcome.withLock { if $0 == nil { $0 = false } }
                outcome.signal()
            case .message(.state(let state)) where state.generation == 20:
                recovered.signal()
            default:
                break
            }
        }
        client.start()
        defer { client.stop() }

        try #require(await outcome.wait())
        #expect(sawAdditiveKind.withLock { $0 })
        try #require(firstOutcome.withLock { $0 } == true)
        #expect(await recovered.wait())
    }
}
