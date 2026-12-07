import JRBarTestSupport
import Synchronization
import Testing
@testable import JRBarCore

extension CoreClientTests {
    @Test("a same-stream reconnect at the empty journal replays its first later event", .hangGuard)
    func reconnectFromEmptyJournal() async throws {
        let stub = ReplayStubCore(path: Self.temporarySocketPath())
        stub.hellos = [
            #"{"t":"hello","v":1,"stream":"synthetic","cursor":null,"capabilities":["event_replay"]}"#,
            #"{"t":"hello","v":1,"stream":"synthetic","cursor":"synthetic:ev-1","capabilities":["event_replay"]}"#,
        ]
        stub.replays = [
            .init(fd: -1, hello: ""),
            .init(fd: -1, hello: "", replayEvents: [[
                "t": "event", "v": 1, "id": "ev-1", "kind": "ask_opened",
                "session": "codex:synthetic", "cursor": "synthetic:ev-1",
            ]], replayCursor: "synthetic:ev-1"),
        ]
        stub.replyToCommands = true
        try stub.start()
        defer { stub.stop() }

        let firstHello = TestSignal()
        let secondHello = TestSignal()
        let ids = Mutex<[String]>([])
        let client = CoreClient(socketPath: stub.path, idleProbeInterval: 3_600) { event in
            switch event {
            case .message(.hello(let hello)):
                if hello.cursor == nil { firstHello.signal() }
                else { secondHello.signal() }
            case .message(.event(let item)):
                ids.withLock { $0.append(item.id) }
            default:
                break
            }
        }
        client.start()
        defer { client.stop() }
        try #require(await firstHello.wait())
        stub.dropClient()
        client.retryNow()
        try #require(await secondHello.wait())

        // The stub replies to replay before it reads the following ping.
        let fence = try await client.send(name: "ping")
        #expect(fence.ok)
        #expect(stub.receivedCommands.last == ["replay_events", "ping"])
        #expect(ids.withLock { $0 } == ["ev-1"])
    }

    @Test("empty-journal replay fetches the ask on the next page", .hangGuard)
    func reconnectFromEmptyJournalFetchesAllPages() async throws {
        let stub = ReplayStubCore(path: Self.temporarySocketPath())
        stub.hellos = [
            #"{"t":"hello","v":1,"stream":"synthetic","cursor":null,"capabilities":["event_replay"]}"#,
            #"{"t":"hello","v":1,"stream":"synthetic","cursor":"synthetic:ev-502","capabilities":["event_replay"]}"#,
        ]
        func event(_ number: Int, kind: String = "completed") -> [String: Any] {
            ["t": "event", "v": 1, "id": "ev-\(number)", "kind": kind,
             "session": "codex:synthetic", "cursor": "synthetic:ev-\(number)"]
        }
        stub.replays = [
            .init(fd: -1, hello: ""),
            .init(fd: -1, hello: "", replayEvents: (1...500).map { event($0) },
                  replayCursor: "synthetic:ev-500", nextPage: [event(501, kind: "ask_opened"), event(502)],
                  nextCursor: "synthetic:ev-502"),
        ]
        stub.pushes = [[], [#"{"t":"event","v":1,"id":"ev-502","kind":"completed","cursor":"synthetic:ev-502"}"#]]
        stub.replyToCommands = true
        try stub.start()
        defer { stub.stop() }

        let firstHello = TestSignal()
        let secondHello = TestSignal()
        let ids = Mutex<[String]>([])
        let client = CoreClient(socketPath: stub.path, idleProbeInterval: 3_600) { event in
            switch event {
            case .message(.hello(let hello)):
                if hello.cursor == nil { firstHello.signal() }
                else { secondHello.signal() }
            case .message(.event(let item)):
                ids.withLock { $0.append(item.id) }
            default:
                break
            }
        }
        client.start()
        defer { client.stop() }
        try #require(await firstHello.wait())
        stub.dropClient()
        client.retryNow()
        try #require(await secondHello.wait())

        // The first ping fences page one. The next fences any page it requested.
        _ = try await client.send(name: "ping")
        _ = try await client.send(name: "ping")
        let replayCommands = stub.receivedCommands.last?.filter { $0 == "replay_events" }
        #expect(replayCommands?.count == 2)
        #expect(ids.withLock { $0 } == ["ev-502"] + (1...501).map { "ev-\($0)" })
    }
}
