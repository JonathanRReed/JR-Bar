import CoreGraphics
import Foundation
import QuartzCore

/// Adjacent tiles overlap by two stops. The clip edge can land anywhere
/// between those stops without changing the interpolated colour.
struct ScreenBarGradientTile: Equatable, Sendable {
    let stops: ClosedRange<Int>
    let lower: CGFloat
    let upper: CGFloat

    static let valuesPerTurn = 4_096

    static func partition(locations: [NSNumber], frames: Int) -> [Self] {
        guard locations.count >= 2 else { return [] }
        let last = locations.count - 1
        // Balance the slices. A short final slice can use a different
        // Core Animation gradient shader and dither differently.
        let span = max(1, valuesPerTurn / max(1, frames) - 2)
        let advances = last - 1
        let count = max(1, (advances + span - 1) / span)
        let (width, remainder) = advances.quotientAndRemainder(dividingBy: count)
        var result: [Self] = []
        var first = 0
        var lower: CGFloat = 0
        for index in 0..<count {
            let end = first + width + (index < remainder ? 1 : 0) + 1
            let upper = end == last ? 1
                : CGFloat((locations[end - 1].doubleValue + locations[end].doubleValue) / 2)
            result.append(Self(stops: first...end, lower: lower, upper: upper))
            first = end - 1
            lower = upper
        }
        return result
    }

    func clip(in frame: CGRect, scale: CGFloat) -> CGRect {
        func edge(_ fraction: CGFloat) -> CGFloat {
            if fraction == 0 { return 0 }
            if fraction == 1 { return frame.width }
            let windowX = frame.minX + frame.width * fraction
            let local = (windowX * scale).rounded() / scale - frame.minX
            return min(frame.width, max(0, local))
        }
        let x = edge(lower)
        return CGRect(x: x, y: 0, width: max(0, edge(upper) - x), height: frame.height)
    }
}

/// Staged gradients use the full band's coordinate space. Their clips
/// only decide which device pixels each one paints.
@MainActor
final class ScreenBarGradientTiles {
    struct Entry {
        let slice: ScreenBarGradientTile
        let clip: CALayer
        let gradient: CAGradientLayer
    }

    let root: CALayer
    let entries: [Entry]

    init(slices: [ScreenBarGradientTile], locations: [NSNumber], rest: [CGColor]) {
        let staging = CALayer()
        staging.isHidden = true
        root = staging
        entries = slices.map { slice in
            let clip = CALayer()
            clip.masksToBounds = true
            staging.addSublayer(clip)
            let gradient = CAGradientLayer()
            gradient.startPoint = CGPoint(x: 0, y: 0.5)
            gradient.endPoint = CGPoint(x: 1, y: 0.5)
            gradient.locations = Array(locations[slice.stops])
            gradient.colors = Array(rest[slice.stops])
            clip.addSublayer(gradient)
            return Entry(slice: slice, clip: clip, gradient: gradient)
        }
    }

    func layout(in frame: CGRect, scale: CGFloat) {
        root.frame = CGRect(origin: .zero, size: frame.size)
        for entry in entries {
            let clip = entry.slice.clip(in: frame, scale: scale)
            entry.clip.frame = clip
            entry.gradient.frame = CGRect(x: -clip.minX, y: 0, width: frame.width, height: frame.height)
        }
    }

    static func nextTurn() async {
        await withCheckedContinuation { continuation in
            let observer = CFRunLoopObserverCreateWithHandler(nil, CFRunLoopActivity.beforeWaiting.rawValue,
                                                               false, 0) { _, _ in
                continuation.resume()
                CFRunLoopWakeUp(CFRunLoopGetMain())
            }
            CFRunLoopAddObserver(CFRunLoopGetMain(), observer, .commonModes)
        }
    }
}
