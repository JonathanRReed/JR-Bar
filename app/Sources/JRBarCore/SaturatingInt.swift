import Foundation

extension Int {
    /// Truncates finite input toward zero. Values past the ends stop at the
    /// nearest bound. NaN and infinity carry no number.
    public init?(clampingFinite value: Double, to bounds: ClosedRange<Int> = Int.min...Int.max) {
        guard value.isFinite else { return nil }
        if value <= Double(bounds.lowerBound) {
            self = bounds.lowerBound
        } else if value >= Double(bounds.upperBound) {
            self = bounds.upperBound
        } else {
            self = Int(value)
        }
    }

    /// The older display conversion caps at a quadrillion and always returns
    /// a number. Use the failable conversion when a reading can be missing.
    public init(saturating value: Double) {
        let limit = 1_000_000_000_000_000
        self = Int(clampingFinite: value, to: -limit...limit)
            ?? (value.isNaN ? 0 : (value.sign == .minus ? -limit : limit))
    }

    /// Adds counters without trapping when their sum exceeds Int's bounds.
    public func saturatingAdd(_ other: Int) -> Int {
        let (sum, overflow) = addingReportingOverflow(other)
        guard overflow else { return sum }
        return other < 0 ? .min : .max
    }
}

extension Int32 {
    /// An OS process ID must be positive and fit in pid_t.
    public init?<Value: BinaryInteger>(processID value: Value) {
        guard value > 0 else { return nil }
        self.init(exactly: value)
    }
}
