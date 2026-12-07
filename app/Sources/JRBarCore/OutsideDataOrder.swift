extension Sequence {
    /// Keeps the first row for each identity in the order it was received.
    public func firstRows<Key: Hashable>(by key: (Element) -> Key) -> [Element] {
        var seen = Set<Key>()
        return filter { seen.insert(key($0)).inserted }
    }
}

public enum TimestampOrder {
    /// Missing and non-finite dates sort last. Equal times keep their input order.
    public static func newest(_ left: Double?, _ right: Double?) -> Bool {
        finite(left, fallback: -.infinity) > finite(right, fallback: -.infinity)
    }

    public static func oldest(_ left: Double?, _ right: Double?) -> Bool {
        finite(left, fallback: .infinity) < finite(right, fallback: .infinity)
    }

    static func finite(_ timestamp: Double?, fallback: Double) -> Double {
        guard let timestamp, timestamp.isFinite else { return fallback }
        return timestamp
    }
}
