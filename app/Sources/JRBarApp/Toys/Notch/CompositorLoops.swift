import AppKit
import QuartzCore
import SwiftUI

@MainActor
enum CompositorLoop {
    static func animation(keyPath: String, values: [Any], period: TimeInterval, interval: TimeInterval,
                          phase: TimeInterval, on layer: CALayer) -> CAKeyframeAnimation {
        let animation = CAKeyframeAnimation(keyPath: keyPath)
        animation.values = values
        animation.duration = period
        animation.beginTime = layer.convertTime(CACurrentMediaTime(), from: nil) - phase
        animation.repeatCount = .infinity
        animation.calculationMode = .linear
        let fps = Float(1 / interval)
        animation.preferredFrameRateRange = CAFrameRateRange(minimum: fps, maximum: fps, preferred: fps)
        return animation
    }

    static func phase(period: TimeInterval) -> TimeInterval {
        Date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: period)
    }
}

/// Lets an attached layer run only while it has an awake, visible window.
@MainActor
class CompositorMotionView: NSView {
    private var displayAsleep = false

    override init(frame: NSRect) {
        super.init(frame: frame)
        wantsLayer = true
        let center = NSWorkspace.shared.notificationCenter
        center.addObserver(self, selector: #selector(sleepChanged), name: NSWorkspace.screensDidSleepNotification, object: nil)
        center.addObserver(self, selector: #selector(sleepChanged), name: NSWorkspace.screensDidWakeNotification, object: nil)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { nil }

    isolated deinit {
        NSWorkspace.shared.notificationCenter.removeObserver(self)
        NotificationCenter.default.removeObserver(self)
    }

    var motionVisible: Bool { !displayAsleep && window?.isVisible == true && !isHiddenOrHasHiddenAncestor }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        NotificationCenter.default.removeObserver(self, name: NSWindow.didChangeOcclusionStateNotification, object: nil)
        if let window {
            NotificationCenter.default.addObserver(self, selector: #selector(windowChanged),
                                                   name: NSWindow.didChangeOcclusionStateNotification, object: window)
        }
        updateMotion()
    }

    override func viewDidHide() { super.viewDidHide(); updateMotion() }
    override func viewDidUnhide() { super.viewDidUnhide(); updateMotion() }
    @objc private func windowChanged() { updateMotion() }

    @objc private func sleepChanged(_ note: Notification) {
        displayAsleep = note.name == NSWorkspace.screensDidSleepNotification
        updateMotion()
    }

    func updateMotion() {}
}

struct NotchBreathHost<Content: View>: NSViewRepresentable {
    let interval: TimeInterval
    let content: Content

    func makeNSView(context: Context) -> NotchBreathLayer {
        NotchBreathLayer(frame: .zero)
    }

    func updateNSView(_ view: NotchBreathLayer, context: Context) {
        view.update(content: AnyView(content.environment(\.self, context.environment)), interval: interval)
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: NotchBreathLayer, context: Context) -> CGSize? {
        let size = nsView.fittingSize
        return CGSize(width: proposal.width ?? size.width, height: proposal.height ?? size.height)
    }
}

@MainActor
final class NotchBreathLayer: CompositorMotionView {
    static let period: TimeInterval = 2.6
    static let samples = 120
    private static let key = "notch-breath"
    private var interval: TimeInterval?
    private let host = NSHostingView(rootView: AnyView(EmptyView()))

    override init(frame: NSRect) {
        super.init(frame: frame)
        layer?.opacity = 0.85
        host.sizingOptions = []
        host.autoresizingMask = [.width, .height]
        host.frame = bounds
        addSubview(host)
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { nil }

    override var fittingSize: CGSize { host.fittingSize }

    func update(content: AnyView, interval: TimeInterval) {
        host.rootView = content
        if self.interval != interval {
            self.interval = interval
            layer?.removeAnimation(forKey: Self.key)
            updateMotion()
        }
    }

    static func opacity(at phase: TimeInterval) -> Double {
        0.85 + 0.15 * (1 - cos(phase * 2 * .pi / period)) / 2
    }

    static func phases() -> [Double] {
        (0...samples).map { opacity(at: Double($0) * period / Double(samples)) }
    }

    override func updateMotion() {
        guard let layer, let interval else { return }
        guard motionVisible else {
            layer.removeAnimation(forKey: Self.key)
            return
        }
        guard layer.animation(forKey: Self.key) == nil else { return }
        let animation = CompositorLoop.animation(keyPath: "opacity", values: Self.phases(), period: Self.period,
                                                  interval: interval, phase: CompositorLoop.phase(period: Self.period),
                                                  on: layer)
        layer.add(animation, forKey: Self.key)
    }
}
