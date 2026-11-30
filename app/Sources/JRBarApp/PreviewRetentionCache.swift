import Foundation

/// A small least-recently-used cache with a budget for retained payloads.
struct PreviewRetentionCache<Key: Hashable, Value> {
    let countLimit: Int
    let byteLimit: Int
    private var entries: [Key: (value: Value, bytes: Int, stamp: UInt64)] = [:]
    private var stamp: UInt64 = 0
    private(set) var bytes = 0

    init(countLimit: Int, byteLimit: Int) {
        self.countLimit = countLimit
        self.byteLimit = byteLimit
    }

    var count: Int { entries.count }

    mutating func value(for key: Key) -> Value? {
        guard let hit = entries[key] else { return nil }
        stamp &+= 1
        entries[key]?.stamp = stamp
        return hit.value
    }

    mutating func insert(_ value: Value, for key: Key, bytes cost: Int) {
        if let old = entries.removeValue(forKey: key) { bytes -= old.bytes }
        guard countLimit > 0, cost >= 0, cost <= byteLimit else { return }
        while entries.count >= countLimit || bytes > byteLimit - cost {
            guard let oldest = entries.min(by: { $0.value.stamp < $1.value.stamp }) else { break }
            entries.removeValue(forKey: oldest.key)
            bytes -= oldest.value.bytes
        }
        stamp &+= 1
        entries[key] = (value, cost, stamp)
        bytes += cost
    }

    mutating func trim() {
        entries.removeAll()
        bytes = 0
    }
}
