import AppKit
import QuartzCore

@MainActor
enum StatusBreathTrack {
    static let phases: [Double] = [0.5, 0.75, 0, 0.25]
    static let period: TimeInterval = 2

    static func animation(frames: [CGImage], start: CFTimeInterval, on layer: CALayer) -> CAKeyframeAnimation {
        let animation = CAKeyframeAnimation(keyPath: "contents")
        animation.values = frames
        animation.keyTimes = [0, 0.25, 0.5, 0.75, 1]
        animation.beginTime = layer.convertTime(start, from: nil)
        animation.duration = period
        animation.calculationMode = .discrete
        animation.repeatCount = .infinity
        return animation
    }

    static func setMarkBreathing(_ breathing: Bool, on layer: CALayer) {
        let key = "status-mark-breath"
        if !breathing {
            layer.removeAnimation(forKey: key)
        } else if layer.animation(forKey: key) == nil {
            let opacity = CABasicAnimation(keyPath: "opacity")
            opacity.fromValue = 1
            opacity.toValue = 0.6
            opacity.duration = 0.8
            opacity.timingFunction = CAMediaTimingFunction(name: .linear)
            opacity.autoreverses = true
            opacity.repeatCount = .infinity
            layer.add(opacity, forKey: key)
        }
    }

    static func raster(_ image: NSImage, scale: CGFloat) -> CGImage? {
        let width = Int((image.size.width * scale).rounded(.up))
        let height = Int((image.size.height * scale).rounded(.up))
        guard let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height,
                                         bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                         colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0) else { return nil }
        rep.size = image.size
        guard let context = NSGraphicsContext(bitmapImageRep: rep) else { return nil }
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }
        NSGraphicsContext.current = context
        image.draw(in: NSRect(origin: .zero, size: image.size))
        return rep.cgImage
    }
}
