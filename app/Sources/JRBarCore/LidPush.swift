import Foundation

/// Turns lid angles into the push that rocks the Water effect: one push for
/// one move of the lid, when the move is big enough to be meant. Pure, so
/// it is tested with readings written by hand.
public struct LidPush: Equatable, Sendable {
    /// The sensor flickers by a whole degree; a meant move is well past that.
    public static let leastTurn: Double = 4
    static let flicker: Double = 1
    /// How long the lid lies still before the next move counts as a new one.
    static let restSeconds: TimeInterval = 1
    /// Degrees a second that push as hard as the water can take.
    static let hardest: Double = 60

    /// Where the lid last lay still; nil until it has.
    public private(set) var rest: Double?
    private var pushed = false
    private var lastAngle: Double?
    private var lastAt: TimeInterval = 0
    private var stillAngle: Double?
    private var stillSince: TimeInterval = 0

    public init() {}

    /// The push this reading completes, from -1 (closing fast) to 1
    /// (opening fast), or nil.
    public mutating func note(angle: Double, at now: TimeInterval) -> Double? {
        let before = lastAngle ?? angle
        let elapsed = max(0.1, now - lastAt)
        lastAngle = angle
        lastAt = now
        if let stillAngle, abs(angle - stillAngle) <= Self.flicker {
            if now - stillSince >= Self.restSeconds {
                rest = stillAngle
                pushed = false
            }
        } else {
            stillAngle = angle
            stillSince = now
        }
        guard let rest, !pushed, abs(angle - rest) >= Self.leastTurn else { return nil }
        pushed = true
        let speed = abs(angle - before) / elapsed
        let force = min(1, max(0.3, speed / Self.hardest))
        return angle > rest ? force : -force
    }
}
