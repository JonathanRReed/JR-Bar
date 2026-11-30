import AppKit
import QuartzCore
import JRBarUI
import SwiftUI

/// The decorative playing tell every media surface shares — the island's
/// strip, the Screen Bar's media ear and the card's media row: rounded
/// bars breathing out from their middle like a waveform, each on its
/// own phase at 12 fps, set dressing and not a
/// spectrum (a live audio tap draws the real levels instead, six bands,
/// so six bars here too and nothing jumps when it takes over). Not
/// `live` — paused, out of sight — or under Reduce Motion they stand
/// still in one frozen frame.
struct DecorativeBars: View {
    var count = DecorativeBars.defaultCount
    let live: Bool
    let color: Color
    var barWidth: CGFloat = 2.2
    var spacing: CGFloat = 1.5
    var height: CGFloat = 10
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.renderSnapshot) private var snapshot

    /// The live tap's band count.
    static let defaultCount = 6
    nonisolated static let frameInterval: TimeInterval = 1.0 / 12.0

    /// How the bars tick: their own 12 frames a second and moving while
    /// `live` — unless the Mac asks for restraint (`PowerPolicy`): half the
    /// rate under Low Power Mode or a serious thermal state, and the still
    /// frame under a critical one.
    nonisolated static func cadence(live: Bool, reduceMotion: Bool,
                                    power: PowerPolicy) -> (interval: TimeInterval, moving: Bool) {
        (power.interval(frameInterval), live && !reduceMotion && !power.pauses(occluded: false))
    }

    var body: some View {
        let cadence = Self.cadence(live: live, reduceMotion: reduceMotion, power: PowerConditions.shared.policy)
        Group {
            if snapshot || !cadence.moving {
                HStack(alignment: .center, spacing: spacing) {
                    ForEach(0..<count, id: \.self) { index in
                        Capsule(style: .continuous).fill(color)
                            .frame(width: barWidth, height: Self.barHeight(index: index, at: 0, height: height))
                    }
                }
                .frame(height: height, alignment: .center)
            } else {
                BarMotionHost(config: .init(count: count, color: NSColor(color), width: barWidth,
                                            spacing: spacing, height: height, interval: cadence.interval))
                    .frame(width: barWidth * CGFloat(count) + spacing * CGFloat(max(0, count - 1)), height: height)
            }
        }
        .accessibilityHidden(true)
    }

    /// One bar at `t`: a floor of three tenths of the row, the rest a
    /// bounce on the bar's own phase — the strip's old `|sin(3.2t + 1.9i)|`.
    /// At `t == 0` it is the still frame.
    nonisolated static func barHeight(index: Int, at t: TimeInterval, height: CGFloat) -> CGFloat {
        let floor = height * 0.3
        return floor + (height - floor) * CGFloat(abs(sin(t * 3.2 + Double(index) * 1.9)))
    }
}


private struct BarMotionHost: NSViewRepresentable {
    let config: DecorativeBarLayers.Config

    func makeNSView(context: Context) -> DecorativeBarLayers {
        DecorativeBarLayers(frame: .zero)
    }

    func updateNSView(_ view: DecorativeBarLayers, context: Context) {
        view.configure(config)
    }
}

@MainActor
final class DecorativeBarLayers: CompositorMotionView {
    struct Config: Equatable {
        let count: Int
        let color: NSColor
        let width: CGFloat
        let spacing: CGFloat
        let height: CGFloat
        let interval: TimeInterval
    }

    static let period = Double.pi / 3.2
    private var config: Config?
    private var bars: [CAShapeLayer] = []
    private static let key = "playing"

    func configure(_ config: Config) {
        guard self.config != config else { return }
        self.config = config
        bars.forEach { $0.removeFromSuperlayer() }
        bars = (0..<config.count).map { index in
            let bar = CAShapeLayer()
            let width = config.width * CGFloat(config.count) + config.spacing * CGFloat(max(0, config.count - 1))
            bar.frame = CGRect(x: 0, y: 0, width: width, height: config.height)
            bar.fillColor = config.color.cgColor
            bar.path = Self.path(index: index, phase: 0, config: config)
            layer?.addSublayer(bar)
            return bar
        }
        updateMotion()
    }

    static func path(index: Int, phase: TimeInterval, config: Config) -> CGPath {
        let height = DecorativeBars.barHeight(index: index, at: phase, height: config.height)
        let rect = CGRect(x: CGFloat(index) * (config.width + config.spacing),
                          y: (config.height - height) / 2, width: config.width, height: height)
        return Capsule(style: .continuous).path(in: rect).cgPath
    }

    static func track(index: Int, config: Config, phase: TimeInterval, on layer: CALayer) -> CAKeyframeAnimation {
        let steps = CompositorLoop.stepCount(period: period, interval: config.interval)
        let paths = (0..<steps).map { path(index: index, phase: Double($0) * period / Double(steps), config: config) }
        return CompositorLoop.animation(keyPath: "path", values: paths, period: period,
                                        interval: config.interval, phase: phase, on: layer)
    }

    override func updateMotion() {
        guard let config else { return }
        let phase = CompositorLoop.phase(period: Self.period)
        for (index, bar) in bars.enumerated() {
            guard motionVisible else {
                bar.removeAnimation(forKey: Self.key)
                continue
            }
            guard bar.animation(forKey: Self.key) == nil else { continue }
            bar.add(Self.track(index: index, config: config, phase: phase, on: bar), forKey: Self.key)
        }
    }
}
