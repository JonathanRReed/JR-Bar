import Foundation

/// The last state sent on this connection. The socket reader patches its
/// own copy before the main actor sees it. Wire fields are kept only for
/// the current baseline so later edits can use keys the typed model ignores.
struct CoreStateAccumulator {
    struct Update: Sendable {
        let state: CoreState
        let changed: Set<CoreState.CodingKeys>
        let canCoalesce: Bool
    }

    private var state: CoreState?
    private var baselineFrame: Data?
    private var rawSlices: [CoreState.CodingKeys: JSONValue] = [:]
    private var rawSessions: [String: [String: JSONValue]] = [:]
    private var generations: [CoreState.CodingKeys: Int] = [:]
    private var rejected = false

    @discardableResult
    mutating func replace(_ incoming: CoreState, frame: Data? = nil, preserving previous: CoreState? = nil) -> CoreState {
        var accepted = incoming
        if let prior = previous ?? state {
            accepted.keepLastGoodSlices(from: prior)
            accepted.keepLastGoodProviders(from: prior.usage)
        }
        if accepted.rosterIsStale { accepted.markRosterStale() }
        self = Self()
        state = accepted
        baselineFrame = frame
        return accepted
    }

    mutating func reject() {
        self = Self()
        rejected = true
    }

    mutating func apply(_ delta: CoreStateDelta) throws -> Update? {
        guard !rejected else { return nil }
        if let state, delta.generation <= state.generation { return nil }
        guard var next = state, delta.baseGeneration == next.generation else {
            throw CoreCodecError.malformed("state delta baseline does not match current state")
        }
        guard next.malformedSlices.isEmpty else {
            throw CoreCodecError.malformed("state delta requires a readable snapshot")
        }
        if let baselineFrame {
            let fields = try CoreCodec.stateFields(frame: baselineFrame)
            for (key, value) in fields {
                guard let slice = CoreState.CodingKeys(rawValue: key), Self.patchable.contains(slice) else { continue }
                rawSlices[slice] = value
            }
            rawSessions = Self.sessionFields(fields["sessions"])
            self.baselineFrame = nil
        }

        // Stage both forms of the snapshot. One bad slice refuses the batch.
        var slices = rawSlices
        var sessions = rawSessions
        var accepted = generations
        var changed: Set<CoreState.CodingKeys> = []
        for (name, slice) in delta.slices {
            guard slice.generation > 0 else { throw CoreCodecError.malformed("invalid slice generation") }
            guard let key = CoreState.CodingKeys(rawValue: name), key != .generation, key != .now,
                  slice.generation > accepted[key, default: 0] else { continue }
            if key == .sessions, slice.changes != nil {
                next.sessions = try Self.changedSessions(slice, previous: next.sessions, fields: &sessions)
            } else {
                let raw: JSONValue
                if let edits = slice.patch {
                    let previous = try slices[key] ?? Self.encodedSlice(key, state: next)
                    raw = try Self.patched(previous, edits: edits)
                } else {
                    raw = slice.value
                }
                let value = try ReplyDecoding.decode(CoreState.self, from: .object([name: raw]))
                guard !value.malformedSlices.contains(key) else {
                    throw CoreCodecError.malformed("unreadable state delta slice: \(name)")
                }
                if Self.patchable.contains(key) { slices[key] = raw }
                if key == .sessions { sessions = Self.sessionFields(raw) }
                switch key {
                case .sessions: next.sessions = value.sessions
                case .aggregate: next.aggregate = value.aggregate
                case .asks: next.asks = value.asks
                case .devices: next.devices = value.devices
                case .deviceInventoryPending: next.deviceInventoryPending = value.deviceInventoryPending
                case .deviceInventorySlow: next.deviceInventorySlow = value.deviceInventorySlow
                case .deviceInventoryError: next.deviceInventoryError = value.deviceInventoryError
                case .usage: next.usage = value.usage
                case .power: next.power = value.power
                case .focus: next.focus = value.focus
                case .escalation: next.escalation = value.escalation
                case .health: next.health = value.health
                case .deck: next.deck = value.deck
                case .presence: next.presence = value.presence
                case .firmware: next.firmware = value.firmware
                case .hiddenCount: next.hiddenCount = value.hiddenCount
                case .catalogGeneration: next.catalogGeneration = value.catalogGeneration
                case .settingsGeneration: next.settingsGeneration = value.settingsGeneration
                case .unseenCompletions: next.unseenCompletions = value.unseenCompletions
                case .providerUpdates: next.providerUpdates = value.providerUpdates
                case .peers: next.peers = value.peers
                case .agentGroups: next.agentGroups = value.agentGroups
                case .generation, .now: continue
                }
            }
            changed.insert(key)
            accepted[key] = slice.generation
        }
        if changed.contains(.usage) { next.keepLastGoodProviders(from: state?.usage) }
        next.generation = delta.generation
        next.now = delta.now
        rawSlices = slices
        rawSessions = sessions
        generations = accepted
        // Usage carries sample history; other slices can carry transient
        // state. Only quiet roster and health updates can replace one another.
        // An ask can also ride on a session without an asks slice.
        let canCoalesce = changed.isSubset(of: [.sessions, .health])
            && next.asks.isEmpty && state?.asks.isEmpty == true
            && (!changed.contains(.sessions)
                || (!next.sessions.contains { $0.ask != nil }
                    && state?.sessions.contains { $0.ask != nil } == false))
        state = next
        return Update(state: next, changed: changed, canCoalesce: canCoalesce)
    }

    private static let patchable: Set<CoreState.CodingKeys> = [
        .aggregate, .usage, .power, .focus, .escalation, .health, .deck, .presence, .firmware, .providerUpdates
    ]

    private static func sessionFields(_ value: JSONValue?) -> [String: [String: JSONValue]] {
        var result: [String: [String: JSONValue]] = [:]
        guard case .array(let rows) = value else { return result }
        for case .object(let fields) in rows {
            if case .string(let id) = fields["id"], result[id] == nil { result[id] = fields }
        }
        return result
    }

    private static func changedSessions(_ slice: CoreStateDelta.Slice, previous: [CoreSession],
                                        fields: inout [String: [String: JSONValue]]) throws -> [CoreSession] {
        var rows = previous.reduce(into: [String: CoreSession]()) { $0[$1.id] = $1 }
        for id in slice.removed ?? [] {
            rows[id] = nil
            fields[id] = nil
        }
        for (id, changes) in slice.changes ?? [:] {
            var row = fields[id] ?? [:]
            if fields[id] == nil, let old = rows[id], case .object(let encoded) = try jsonValue(old) {
                row = encoded
            }
            row.merge(changes) { _, newest in newest }
            row["id"] = .string(id)
            rows[id] = try ReplyDecoding.decode(CoreSession.self, from: .object(row))
            fields[id] = row
        }
        let order = slice.order ?? []
        guard Set(order).count == order.count, Set(order) == Set(rows.keys) else {
            throw CoreCodecError.malformed("session order does not match its rows")
        }
        return order.compactMap { rows[$0] }
    }

    private static func jsonValue<Value: Encodable>(_ value: Value) throws -> JSONValue {
        try JSONDecoder().decode(JSONValue.self, from: JSONEncoder().encode(value))
    }

    private static func encodedSlice(_ key: CoreState.CodingKeys, state: CoreState) throws -> JSONValue {
        switch key {
        case .aggregate: try jsonValue(state.aggregate)
        case .usage: try jsonValue(state.usage)
        case .power: try jsonValue(state.power)
        case .focus: try jsonValue(state.focus)
        case .escalation: try jsonValue(state.escalation)
        case .health: state.health ?? .null
        case .deck: try jsonValue(state.deck)
        case .presence: try jsonValue(state.presence)
        case .firmware: try jsonValue(state.firmware)
        case .providerUpdates: try jsonValue(state.providerUpdates)
        default: .null
        }
    }

    private static func patched(_ previous: JSONValue, edits: [CoreStateDelta.Edit]) throws -> JSONValue {
        try edits.reduce(previous) { value, edit in
            guard !edit.path.isEmpty, edit.path.count <= 32 else {
                throw CoreCodecError.malformed("invalid slice path")
            }
            return try editing(value, path: edit.path[...], edit: edit)
        }
    }

    private static func editing(_ value: JSONValue, path: ArraySlice<String>, edit: CoreStateDelta.Edit) throws -> JSONValue {
        guard case .object(var fields) = value, let key = path.first else {
            throw CoreCodecError.malformed("slice path has no object")
        }
        if path.count == 1 {
            if edit.remove == true { fields[key] = nil }
            else { fields[key] = edit.value ?? .null }
        } else {
            guard let child = fields[key] else { throw CoreCodecError.malformed("slice path does not exist") }
            fields[key] = try editing(child, path: path.dropFirst(), edit: edit)
        }
        return .object(fields)
    }
}
