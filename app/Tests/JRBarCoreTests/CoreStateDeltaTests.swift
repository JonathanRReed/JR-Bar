import Foundation
import JRBarTestSupport
import Observation
import Testing
@testable import JRBarCore

@Suite("State slices on the wire", .hangGuard)
@MainActor
struct CoreStateDeltaTests {

    @Test(arguments: [false, true])
    func recoveryWaitsOnTheSameSocketForAReadableSnapshot(badEnvelope: Bool) async throws {
        let stub = CoreClientTests.ReplayStubCore(path: CoreClientTests.temporarySocketPath())
        stub.hellos = [#"{"t":"hello","v":1,"capabilities":["state_slices"]}"#]
        stub.replyToCommands = true
        let health = #"{"t":"state_delta","v":1,"generation":3,"base_generation":2,"slices":{"health":{"generation":2,"value":{"progress":1}}}}"#
        let bad = #"{"t":"state","v":1,"generation":2,"usage":{"providers":false}}"#
        let barrier = #"{"t":"event","v":1,"id":"recovery-barrier","kind":"fixture"}"#
        let rejected = badEnvelope
            ? #"{"t":"state_delta","v":1,"generation":2,"base_generation":1,"slices":false}"#
            : #"{"t":"state_delta","v":1,"generation":2,"base_generation":1,"slices":{"usage":{"generation":2,"value":{"providers":false}}}}"#
        stub.pushes = [
            [#"{"t":"state","v":1,"generation":1}"#, rejected],
            [health, bad, health, barrier],
            [barrier],
        ]
        try stub.start()
        defer { stub.stop() }
        let model = CoreModel(socketPath: stub.path)
        model.start()
        defer { model.stop() }
        try #require(await MockCoreIntegrationTests.wait { model.lastEvent?.id == "recovery-barrier" })
        #expect(stub.receivedCommands.count == 2)
        #expect(model.state?.generation == (badEnvelope ? nil : 1))
        #expect(model.health == nil)
        #expect(!model.isLive)
        #expect(stub.receivedCommands.last?.contains("subscribe") == false)
        stub.pushFrame(#"{"t":"state","v":1,"generation":2}"#)
        stub.pushFrame(health)
        try #require(await MockCoreIntegrationTests.wait { model.state?.generation == 3 })
        // The stub is not observable, so an observed wait would never look again.
        try #require(await yieldUntil { stub.receivedCommands.last?.contains("subscribe") == true })
        #expect(model.isLive)
        #expect(model.health?["progress"]?.doubleValue == 1)
        #expect(stub.receivedCommands.count == 2)
    }

    @Test func unrelatedReaderDeltaKeepsQuotaRetainedAcrossReconnect() throws {
        let model = CoreModel()
        model.apply(.state(CoreState(generation: 1, usage: CoreUsage(providers: [
            CoreProviderUsage(id: "claude", windows: [CoreUsageWindow(name: "Weekly", usedPct: 30)]),
        ]))))
        let frame = try CoreCodec.decode(line: """
        {"t":"state","v":1,"generation":2,"usage":{"providers":[{"id":"claude","windows":false}]}}
        """)
        guard case .state(let snapshot) = frame else { throw CoreCodecError.malformed("expected snapshot") }
        let updateFrame = try CoreCodec.decode(line: """
        {"t":"state_delta","v":1,"generation":3,"base_generation":2,"slices":{"health":{"generation":3,"value":{}}}}
        """)
        guard case .stateDelta(let delta) = updateFrame else { throw CoreCodecError.malformed("expected delta") }
        var reader = CoreStateAccumulator()
        reader.replace(snapshot)
        model.apply(frame)
        let accepted = try reader.apply(delta)
        model.publish(try #require(accepted))
        #expect(model.state?.usage?.providers == model.usage)
        #expect(model.usage.first?.windows.first?.usedPct == 30)
        #expect(model.usage.first?.isStale == true)
    }

    @Test func malformedUsageDeltaWaitsForFullSnapshot() throws {
        let model = CoreModel()
        model.handle(.connected)
        model.apply(try CoreCodec.decode(line: """
        {"t":"state","v":1,"generation":1,"hidden_count":5,
         "usage":{"privacy_mode":false,"providers":[{"id":"claude","instance":"fixture","instance_label":"Fixture account","windows":[{"used_pct":20}]}]}}
        """))
        model.apply(try CoreCodec.decode(line: """
        {"t":"state_delta","v":1,"generation":2,"base_generation":1,"slices":{
         "usage":{"generation":2,"value":{"privacy_mode":true,"providers":false}},
         "hidden_count":{"generation":2,"value":99}}}
        """))
        #expect(model.state?.generation == 1)
        #expect(model.stateRejected != nil)
        #expect(model.hiddenCount == 5)
        #expect(model.state?.usage?.privacyMode == nil)
        #expect(model.usage.first?.instanceLabel == nil)
        model.apply(try CoreCodec.decode(line: """
        {"t":"state_delta","v":1,"generation":3,"base_generation":2,"slices":{
         "usage":{"generation":3,"patch":[{"path":["providers"],"value":[{"id":"claude","windows":[{"used_pct":70}]}]}]}}}
        """))
        #expect(model.state?.generation == 1)
        #expect(model.usage.first?.isStale == true)
        #expect(model.usage.first?.windows.first?.usedPct == 20)
        model.apply(try CoreCodec.decode(line: """
        {"t":"state","v":1,"generation":4,
         "usage":{"privacy_mode":true,"providers":[{"id":"claude","windows":[{"used_pct":70}]}]}}
        """))
        #expect(model.stateRejected == nil)
        #expect(model.state?.usage?.privacyMode == true)
        #expect(model.usage.first?.windows.first?.usedPct == 70)
        #expect(model.usage.first?.isStale == false)
    }
    @Test("session metadata decodes from current and older daemon rows")
    func sessionMetadata() throws {
        let decoder = JSONDecoder()
        let active = try decoder.decode(CoreSession.self, from: Data("""
        {"id":"fixture","provider":"codex","started_at":1,"last_activity_at":2,
         "phase":"tool","ask_kind":"permission","t3_thread_id":"thread-fixture"}
        """.utf8))
        #expect(active.startedAt == 1)
        #expect(active.lastActivityAt == 2)
        #expect(active.phase == .tool)
        #expect(active.askKind == .permission)
        #expect(active.t3ThreadId == "thread-fixture")
        let legacy = try decoder.decode(CoreSession.self, from: Data(#"{"id":"legacy"}"#.utf8))
        #expect(legacy.phase == nil && legacy.t3ThreadId == nil && legacy.startedAt == nil)
        let future = try decoder.decode(CoreSession.self, from: Data("""
        {"id":"future","phase":"future-phase","ask_kind":"future-ask","started_at":false,
         "t3_thread_id":42,"future_key":true}
        """.utf8))
        #expect(future.phase == nil && future.askKind == nil)
        #expect(future.startedAt == nil && future.t3ThreadId == nil)
    }

    @Test("quiet deltas merge without crossing asks, events or a taken slot")
    func coalescedDeliveryBarriers() throws {
        var accumulator = CoreStateAccumulator()
        accumulator.replace(CoreState(generation: 1, sessions: [CoreSession(id: "a", provider: "claude")]))
        func update(_ generation: Int, _ slices: String) throws -> CoreStateAccumulator.Update {
            let frame = try CoreCodec.decode(line: """
            {"t":"state_delta","v":1,"generation":\(generation),"base_generation":\(generation - 1),"slices":{\(slices)}}
            """)
            guard case .stateDelta(let delta) = frame else {
                throw CoreCodecError.malformed("expected state delta")
            }
            let decoded = try accumulator.apply(delta)
            return try #require(decoded)
        }
        let roster = try update(2, #""sessions":{"generation":2,"changes":{"a":{"mode":"working"}},"removed":[],"order":["a"]}"#)
        let health = try update(3, #""health":{"generation":3,"value":{"fixture":true}}"#)
        let opening = try update(4, #""sessions":{"generation":4,"changes":{"a":{"ask":{"request":"fixture"}}},"removed":[],"order":["a"]}"#)
        let clearing = try update(5, #""sessions":{"generation":5,"changes":{"a":{"ask":null}},"removed":[],"order":["a"]}"#)
        let settled = try update(6, "")
        let afterEvent = try update(7, "")
        let afterDrain = try update(8, "")
        #expect(!opening.canCoalesce && !clearing.canCoalesce)
        #expect(opening.state.sessions.first?.ask?.id == "fixture")

        var delivery = CoreStateDelivery()
        let firstSlot = delivery.enqueue(roster)
        let first = try #require(firstSlot)
        let healthSlot = delivery.enqueue(health)
        #expect(healthSlot == nil)
        let openedSlot = delivery.enqueue(opening)
        let opened = try #require(openedSlot)
        let closedSlot = delivery.enqueue(clearing)
        let closed = try #require(closedSlot)
        let priorSlot = delivery.enqueue(settled)
        let prior = try #require(priorSlot)
        delivery.seal()
        let laterSlot = delivery.enqueue(afterEvent)
        let later = try #require(laterSlot)
        let merged = try #require(first.take())
        #expect(merged.state.generation == 3 && merged.changed == [.sessions, .health])
        #expect(opened.take()?.state.sessions.first?.ask?.id == "fixture")
        let closedUpdate = try #require(closed.take())
        #expect(closedUpdate.state.sessions.first?.ask == nil)
        #expect(prior.take()?.state.generation == 6)
        #expect(later.take()?.state.generation == 7)
        #expect(later.take() == nil)
        let lastSlot = delivery.enqueue(afterDrain)
        let last = try #require(lastSlot)
        #expect(last.take()?.state.generation == 8)
    }

    @Test("roster fields and nested health edits preserve other facts")
    func edits() throws {
        let core = CoreModel()
        core.apply(.state(CoreState(generation: 1, sessions: [
            CoreSession(id: "a", provider: "claude", mode: "working"),
            CoreSession(id: "b", provider: "codex", mode: "working"),
        ], health: .object(["source": .object(["fresh": .bool(true), "detail": .string("kept")])]))))
        core.apply(try CoreCodec.decode(line: """
        {"t":"state_delta","v":1,"generation":2,"base_generation":1,"slices":{
          "sessions":{"generation":1,"changes":{"b":{"mode":"idle"}},"removed":[],"order":["b","a"]},
          "health":{"generation":1,"patch":[{"path":["source","fresh"],"value":false}]}
        }}
        """))
        #expect(core.allSessions.map(\.id) == ["b", "a"])
        #expect(core.allSessions[0].mode == "idle")
        #expect(core.allSessions[1].mode == "working")
        #expect(core.health == .object(["source": .object(["fresh": .bool(false), "detail": .string("kept")])]))
    }
    @Test("a delta changes its slice and leaves unrelated observation armed")
    func observation() throws {
        let model = CoreModel()
        model.handle(.connected)
        model.apply(.state(CoreState(generation: 1, sessions: [CoreSession(id: "fixture", provider: "claude")])))
        let flag = CoreModelObservationTests.Tripped()
        withObservationTracking { _ = model.allSessions } onChange: { flag.fired = true }
        let frame = try CoreCodec.decode(line: """
        {"t":"state_delta","v":1,"generation":2,"base_generation":1,"now":100,"slices":{"hidden_count":{"generation":1,"value":3}}}
        """)
        model.apply(frame)
        #expect(model.hiddenCount == 3)
        #expect(model.state?.hiddenCount == 3)
        #expect(model.state?.generation == 2)
        #expect(model.allSessions.map(\.id) == ["fixture"])
        #expect(!flag.fired)
        #expect(model.isLive)
    }

    @Test("skipped, reordered and missing baselines reject the entire delta until a full state")
    func missedBaseline() throws {
        for baseline in ["2", "4", "null"] {
            let model = CoreModel()
            model.handle(.connected)
            model.apply(.state(CoreState(generation: 3, health: .object(["left": .number(2), "right": .number(0)]),
                                        hiddenCount: 7)))
            model.apply(try CoreCodec.decode(line: """
            {"t":"state_delta","v":1,"generation":5,"base_generation":\(baseline),"slices":{
              "hidden_count":{"generation":3,"value":9},
              "health":{"generation":3,"patch":[{"path":["right"],"value":3}]}
            }}
            """))
            #expect(model.state?.generation == 3)
            #expect(model.hiddenCount == 7)
            #expect(model.health == .object(["left": .number(2), "right": .number(0)]))
            #expect(model.stateRejected != nil)
            #expect(!model.isLive)
            // A later delta cannot clear rejection. Only a full snapshot can.
            model.apply(try CoreCodec.decode(line: """
            {"t":"state_delta","v":1,"generation":6,"base_generation":3,"slices":{}}
            """))
            #expect(model.state?.generation == 3)
            model.apply(.state(CoreState(generation: 6, hiddenCount: 9)))
            #expect(model.isLive)
            #expect(model.hiddenCount == 9)
        }
    }

    @Test("coalesced generation jumps apply when based on the current transmitted state")
    func coalescedBaseline() throws {
        let model = CoreModel()
        model.apply(.state(CoreState(generation: 2, hiddenCount: 0)))
        let frame = try CoreCodec.decode(line: """
        {"t":"state_delta","v":1,"generation":5,"base_generation":2,"slices":{"hidden_count":{"generation":2,"value":3}}}
        """)
        model.apply(frame)
        #expect(model.hiddenCount == 3)
        model.apply(frame) // Repeated or reordered old frames do not regress it.
        #expect(model.state?.generation == 5)
        #expect(model.stateRejected == nil)
    }

    @Test("an unreadable delta reconnects and receives a full snapshot", arguments: [2, 3, 4])
    func baselineRecoveryOverSocket(baseline: Int) async throws {
        let stub = CoreClientTests.ReplayStubCore(path: CoreClientTests.temporarySocketPath())
        stub.hellos = [#"{"t":"hello","v":1,"capabilities":["state_slices"]}"#]
        stub.replyToCommands = true
        let value = baseline == 3 ? "false" : "99"
        let brokenDelta = "{\"t\":\"state_delta\",\"v\":1,\"generation\":5,\"base_generation\":\(baseline),"
            + "\"slices\":{\"hidden_count\":{\"generation\":3,\"value\":\(value)}}}"
        stub.pushes = [
            [
                #"{"t":"state","v":1,"generation":3,"hidden_count":7}"#,
                brokenDelta,
            ],
            [#"{"t":"state","v":1,"generation":7,"hidden_count":9}"#],
        ]
        try stub.start()
        defer { stub.stop() }
        let model = CoreModel(socketPath: stub.path)
        model.start()
        defer { model.stop() }
        let firstConnection = model.eventGeneration
        try #require(await MockCoreIntegrationTests.wait { model.isLive && model.state?.generation == 7 })
        #expect(model.eventGeneration > firstConnection)
        #expect(stub.receivedCommands.count == 2)
        #expect(model.hiddenCount == 9)
        #expect(model.stateRejected == nil)
    }

    @Test("wire patches keep opaque fields across generations")
    func opaqueWireBaseline() async throws {
        let stub = CoreClientTests.ReplayStubCore(path: CoreClientTests.temporarySocketPath())
        stub.hellos = [#"{"t":"hello","v":1,"capabilities":["state_slices"]}"#]
        stub.replyToCommands = true
        stub.pushes = [[
            #"{"t":"state","v":1,"generation":1,"aggregate":{"future":{"original":1}},"sessions":[{"id":"a","provider":"claude","mode":"working"}]}"#,
            #"{"t":"state_delta","v":1,"generation":2,"base_generation":1,"slices":{"aggregate":{"generation":1,"patch":[{"path":["future","new"],"value":{"value":1}}]}}}"#,
            #"{"t":"state_delta","v":1,"generation":3,"base_generation":2,"slices":{"aggregate":{"generation":2,"patch":[{"path":["future","new","value"],"value":null}]},"hidden_count":{"generation":1,"value":9}}}"#,
        ]]
        try stub.start()
        defer { stub.stop() }
        let model = CoreModel(socketPath: stub.path)
        model.start()
        defer { model.stop() }
        let connection = model.eventGeneration
        try #require(await MockCoreIntegrationTests.wait { model.isLive && model.state?.generation == 3 })
        #expect(model.eventGeneration == connection)
        #expect(model.aggregate == CoreAggregate())
        #expect(model.hiddenCount == 9)
        #expect(model.allSessions.map(\.id) == ["a"])
        #expect(model.stateRejected == nil)
    }

    @Test("a malformed edit leaves every slice and the generation at the accepted baseline")
    func atomicRejection() throws {
        let model = CoreModel()
        let row = CoreSession(id: "a", provider: "claude", mode: "working")
        model.apply(.state(CoreState(generation: 1, sessions: [row], health: .object([:]), hiddenCount: 7)))
        model.apply(try CoreCodec.decode(line: """
        {"t":"state_delta","v":1,"generation":2,"base_generation":1,"slices":{
          "sessions":{"generation":1,"changes":{"a":{"mode":"idle"}},"removed":[],"order":["a"]},
          "hidden_count":{"generation":1,"value":9},
          "health":{"generation":1,"patch":[{"path":["missing","value"],"value":false}]}
        }}
        """))
        #expect(model.allSessions == [row])
        #expect(model.hiddenCount == 7)
        #expect(model.state?.generation == 1)
        #expect(model.stateRejected != nil)
    }

    @Test("generations, nullable fields and reconnects preserve the snapshot boundary")
    func boundaries() throws {
        let model = CoreModel()
        let delta = try CoreCodec.decode(line: """
        {"t":"state_delta","v":1,"generation":3,"base_generation":2,"slices":{"hidden_count":{"generation":2,"value":4}}}
        """)
        model.apply(delta)
        #expect(model.state == nil)
        model.apply(.state(CoreState(generation: 2)))
        model.apply(delta)
        #expect(model.hiddenCount == 4)
        model.apply(try CoreCodec.decode(line: """
        {"t":"state_delta","v":1,"generation":4,"base_generation":3,"slices":{"hidden_count":{"generation":1,"value":8}}}
        """))
        #expect(model.hiddenCount == 4)
        model.apply(try CoreCodec.decode(line: """
        {"t":"state_delta","v":1,"generation":5,"base_generation":4,"slices":{"hidden_count":{"generation":3,"value":null}}}
        """))
        #expect(model.hiddenCount == nil)
        model.handle(.disconnected(reason: "fixture"))
        model.apply(delta)
        #expect(model.state == nil)
        model.apply(.state(CoreState(generation: 1)))
        model.apply(delta)
        #expect(model.hiddenCount == nil)
        #expect(model.stateRejected != nil)
    }
}
