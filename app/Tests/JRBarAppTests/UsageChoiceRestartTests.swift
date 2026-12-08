import Testing
@testable import JRBarApp
@testable import JRBarCore

@Suite
@MainActor
struct UsageChoiceRestartTests {
    @Test(arguments: [1, 40], [false, true])
    func freshDaemonSettingsRetireOlderChoiceAcknowledgements(firstGeneration: Int, namedStream: Bool) async throws {
        let core = CoreModel()
        core.handle(.connected)
        core.apply(.hello(CoreHello(stream: namedStream ? "synthetic-old" : nil)))
        core.apply(.state(CoreState()))
        let store = UsageCenterStore(core: core)
        store.readProviderRows = { [] }

        func push(_ generation: Int, days: Int, metric: String) {
            core.apply(.settings(CoreSettings(generation: generation, schema: CoreProtocol.knownSettingsSchema,
                document: .object(["usage_graph_days": .number(Double(days)), "usage_display_mode": .string(metric)]))))
            store.coreDidChange()
        }

        push(40, days: 7, metric: "tokens")
        store.writeSetting = { path, _ in
            let generation = path == SettingsPath("usage_graph_days") ? 41.0 : 42.0
            return CoreReply(id: "synthetic", ok: true, result: .object(["generation": .number(generation)]))
        }
        let rangeWrite = try #require(store.setRange(.month))
        let metricWrite = try #require(store.setMetric(.cost))
        await rangeWrite.value
        await metricWrite.value
        #expect(store.range == .month)
        #expect(store.metric == .cost)

        core.handle(.disconnected(reason: "synthetic restart"))
        store.coreDidChange()
        core.handle(.connected)
        core.apply(.hello(CoreHello(stream: namedStream ? "synthetic-new" : nil)))
        core.apply(.state(CoreState()))
        push(firstGeneration, days: 90, metric: "tokens")
        #expect(store.range == .quarter)
        #expect(store.metric == .tokens)
        push(firstGeneration + 1, days: 7, metric: "cost")
        #expect(store.range == .week)
        #expect(store.metric == .cost)
    }

    @Test func sameDaemonReconnectKeepsTheChoiceUntilItsPushArrives() async throws {
        let core = CoreModel()
        let store = UsageCenterStore(core: core)
        store.readProviderRows = { [] }

        func connect() {
            core.handle(.connected)
            core.apply(.hello(CoreHello(stream: "synthetic")))
            core.apply(.state(CoreState()))
        }

        func push(_ generation: Int, days: Int, metric: String) {
            let document: JSONValue = .object([
                "usage_graph_days": .number(Double(days)),
                "usage_display_mode": .string(metric),
            ])
            core.apply(.settings(CoreSettings(generation: generation, document: document)))
            store.coreDidChange()
        }

        connect()
        push(40, days: 7, metric: "tokens")
        store.writeSetting = { _, _ in
            CoreReply(id: "synthetic", ok: true, result: .object(["generation": .number(41)]))
        }
        let rangeWrite = try #require(store.setRange(.month))
        let metricWrite = try #require(store.setMetric(.cost))
        await rangeWrite.value
        await metricWrite.value

        core.handle(.disconnected(reason: "synthetic reconnect"))
        connect()
        push(40, days: 7, metric: "tokens")
        #expect(store.range == .month)
        #expect(store.metric == .cost)
        push(41, days: 30, metric: "cost")
        push(42, days: 90, metric: "tokens")
        #expect(store.range == .quarter)
        #expect(store.metric == .tokens)
    }
}
